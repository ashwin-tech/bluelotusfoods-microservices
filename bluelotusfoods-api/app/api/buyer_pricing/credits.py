"""
Buyer-graded credits on fulfilled POs.

A credit is a $/lb reduction on a fish. The buyer grades fish after delivery,
and the same dollar amount is passed down to the vendor:

    credit $          = credit_per_lb × weight_lbs   (weight from the BPL)
    buyer net $/lb    = sold $/lb − credit_per_lb
    vendor credit $   = credit $                     (pass-through)
    vendor credit/kg  = credit_per_lb × 2.205   (canonical KG_TO_LBS)
    vendor net $/kg   = vendor $/kg − commission/kg − vendor credit/kg

Commission (per KG, from the vendor's quote) is never reduced by a credit and
a credit is never reduced by commission. BLF pays invoice − commission − credit. The owner
credit note shows prices already net of commission and never names it.

Credits attach to the most specific BPL level available:
    piece — per-fish BPL (bpl_item_id + bpl_piece_id)
    box   — range-mode box with no pieces (bpl_item_id only)
    item  — uploaded BPL file with no boxes (neither)

Only species flagged fish_species.credit_eligible (set in Admin) can be credited.

Status: draft → submitted (→ sent, once the credit note email exists).
"""
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException
from psycopg2.extras import RealDictCursor
from pydantic import BaseModel, Field
import logging
import httpx

from app.core.settings import settings
from app.db.db import get_conn
from app.db.queries import DatabaseQueries
from app.services.pricing_calculations import kg_to_lbs, price_per_lb_to_per_kg

logger = logging.getLogger(__name__)
router = APIRouter()

CENTS = Decimal('0.01')

ReasonCode = Literal[
    'grade_downgrade', 'soft_flesh', 'bruising', 'temperature',
    'parasites', 'discoloration', 'short_weight', 'other',
]


class CreditLineIn(BaseModel):
    po_item_id: int
    bpl_item_id: Optional[int] = None
    bpl_piece_id: Optional[int] = None
    credit_per_lb: Decimal = Field(gt=0)
    reason_code: ReasonCode
    notes: Optional[str] = None


class SaveCreditRequest(BaseModel):
    notes: Optional[str] = None
    actor_name: Optional[str] = None
    lines: List[CreditLineIn]


class CreditActionRequest(BaseModel):
    actor_name: Optional[str] = None


REASON_LABELS = {
    'grade_downgrade': 'Grade downgrade', 'soft_flesh': 'Soft flesh', 'bruising': 'Bruising',
    'temperature': 'Temperature', 'parasites': 'Parasites', 'discoloration': 'Discoloration',
    'short_weight': 'Short weight', 'other': 'Other',
}


def _dec(v) -> Decimal:
    return Decimal(str(v)) if v is not None else Decimal('0')


def _load_po_context(cur, po_id: int) -> Dict:
    """Load PO header, BPLs, accepted items, boxes and pieces for a PO."""
    cur.execute(DatabaseQueries.CREDITS['get_po_header'], (po_id,))
    header = cur.fetchone()
    if not header:
        raise HTTPException(status_code=404, detail="Purchase order not found")

    cur.execute(DatabaseQueries.CREDITS['get_bpls'], (po_id,))
    bpls = [dict(r) for r in cur.fetchall()]

    cur.execute(DatabaseQueries.CREDITS['get_po_items'], (po_id,))
    items = {r['po_item_id']: dict(r) for r in cur.fetchall()}

    cur.execute(DatabaseQueries.CREDITS['get_bpl_boxes'], (po_id,))
    boxes = {r['bpl_item_id']: dict(r) for r in cur.fetchall()}

    cur.execute(DatabaseQueries.CREDITS['get_bpl_pieces'], (po_id,))
    pieces = {r['bpl_piece_id']: dict(r) for r in cur.fetchall()}

    for box in boxes.values():
        box['pieces'] = []
    for piece in pieces.values():
        boxes[piece['bpl_item_id']]['pieces'].append(piece)

    # Why credits can't be edited right now, if anything blocks them
    blocked_reason = None
    if header['po_status'] != 'fulfilled':
        blocked_reason = f"PO is '{header['po_status']}'; credits require a fulfilled PO"
    elif not bpls:
        blocked_reason = "No BPL has been generated for this PO"
    elif any(b['status'] not in ('completed', 'sent') for b in bpls):
        blocked_reason = "BPL is still a draft"
    elif not any(i['credit_eligible'] for i in items.values()):
        blocked_reason = "No species on this PO are eligible for credits"

    return {
        'header': dict(header),
        'bpls': bpls,
        'items': items,
        'boxes': boxes,
        'pieces': pieces,
        'blocked_reason': blocked_reason,
    }


def _build_response(cur, po_id: int) -> Dict:
    """BPL tree grouped by PO item, with credit lines merged in and totals."""
    ctx = _load_po_context(cur, po_id)

    cur.execute(DatabaseQueries.CREDITS['get'], (po_id,))
    credit = cur.fetchone()
    lines = []
    if credit:
        cur.execute(DatabaseQueries.CREDITS['get_lines'], (credit['id'],))
        lines = [dict(r) for r in cur.fetchall()]

    by_piece = {l['bpl_piece_id']: l for l in lines if l['bpl_piece_id']}
    by_box = {l['bpl_item_id']: l for l in lines if l['bpl_item_id'] and not l['bpl_piece_id']}
    by_item = {l['po_item_id']: l for l in lines if not l['bpl_item_id']}

    items_out = []
    totals = {k: Decimal('0') for k in (
        'vendor_invoice', 'buyer_invoice', 'credit_amount', 'credited_weight_kg')}

    for item in ctx['items'].values():
        item_boxes = [b for b in ctx['boxes'].values() if b['po_item_id'] == item['po_item_id']]
        item_lines = [l for l in lines if l['po_item_id'] == item['po_item_id']]
        item_credit = sum((_dec(l['credit_amount']) for l in item_lines), Decimal('0'))

        for box in item_boxes:
            box['credit_level'] = 'piece' if box['pieces'] else 'box'
            box['credit'] = by_box.get(box['bpl_item_id'])
            for piece in box['pieces']:
                piece['credit'] = by_piece.get(piece['bpl_piece_id'])

        # Invoice on the fulfilled weight, same as the fulfilled-PO report;
        # fall back to the BPL weight when the vendor didn't record one.
        # Both are returned so the UI can flag a mismatch.
        bpl_weight_kg = (
            sum((_dec(b['net_weight_kg']) for b in item_boxes), Decimal('0'))
            if item_boxes else None
        )
        if item['fulfilled_weight_kg'] is not None:
            weight_kg = _dec(item['fulfilled_weight_kg'])
        else:
            weight_kg = bpl_weight_kg or Decimal('0')
        vendor_invoice = weight_kg * _dec(item['vendor_price_per_kg'])
        buyer_invoice = (
            kg_to_lbs(weight_kg) * _dec(item['buyer_price_per_lb'])
            if item['buyer_price_per_lb'] is not None else None
        )

        items_out.append({
            **item,
            'credit_level': 'item' if not item_boxes else None,
            'credit': by_item.get(item['po_item_id']),
            'boxes': item_boxes,
            'bpl_weight_kg': bpl_weight_kg,
            'invoice_weight_kg': weight_kg,
            'invoice_weight_lbs': kg_to_lbs(weight_kg).quantize(CENTS),
            'credit_amount': item_credit,
            'vendor_invoice': vendor_invoice.quantize(CENTS),
            'buyer_invoice': buyer_invoice.quantize(CENTS) if buyer_invoice is not None else None,
        })

        totals['vendor_invoice'] += vendor_invoice
        totals['buyer_invoice'] += buyer_invoice or Decimal('0')
        totals['credit_amount'] += item_credit
        totals['credited_weight_kg'] += sum((_dec(l['weight_kg']) for l in item_lines), Decimal('0'))

    totals = {k: v.quantize(CENTS) for k, v in totals.items()}
    totals['net_vendor_invoice'] = totals['vendor_invoice'] - totals['credit_amount']
    totals['net_buyer_invoice'] = totals['buyer_invoice'] - totals['credit_amount']
    totals['credited_weight_lbs'] = kg_to_lbs(totals['credited_weight_kg']).quantize(CENTS)

    return {
        'success': True,
        'po': ctx['header'],
        'bpls': ctx['bpls'],
        'can_edit': ctx['blocked_reason'] is None and (not credit or credit['status'] == 'draft'),
        'blocked_reason': ctx['blocked_reason'],
        'credit': dict(credit) if credit else None,
        'items': items_out,
        'totals': totals,
    }


def _resolve_line(ctx: Dict, line: CreditLineIn) -> Dict:
    """Validate a line's target against the PO's BPL and return the row to insert."""
    item = ctx['items'].get(line.po_item_id)
    if not item:
        raise HTTPException(status_code=400, detail=f"PO item {line.po_item_id} is not an accepted item on this PO")
    label = f"{item['fish_name']} {item['grade_name']}"
    if not item['credit_eligible']:
        raise HTTPException(
            status_code=400,
            detail=f"{item['fish_name']} is not eligible for credits (Admin → Products → Fish Species)",
        )

    bpl_item_id = line.bpl_item_id
    if line.bpl_piece_id is not None:
        piece = ctx['pieces'].get(line.bpl_piece_id)
        if not piece:
            raise HTTPException(status_code=400, detail=f"Fish {line.bpl_piece_id} is not on this PO's BPL")
        box = ctx['boxes'][piece['bpl_item_id']]
        if bpl_item_id is not None and bpl_item_id != box['bpl_item_id']:
            raise HTTPException(status_code=400, detail=f"Fish {line.bpl_piece_id} is not in box {bpl_item_id}")
        if box['po_item_id'] != line.po_item_id:
            raise HTTPException(status_code=400, detail=f"Fish {line.bpl_piece_id} does not belong to {label}")
        bpl_item_id = box['bpl_item_id']
        weight_kg = _dec(piece['weight_kg'])
    elif bpl_item_id is not None:
        box = ctx['boxes'].get(bpl_item_id)
        if not box or box['po_item_id'] != line.po_item_id:
            raise HTTPException(status_code=400, detail=f"Box {bpl_item_id} does not belong to {label}")
        if box['pieces']:
            raise HTTPException(status_code=400, detail=f"Box {box['box_number']} lists individual fish; credit each fish instead")
        weight_kg = _dec(box['net_weight_kg'])
    else:
        if any(b['po_item_id'] == line.po_item_id for b in ctx['boxes'].values()):
            raise HTTPException(status_code=400, detail=f"{label} has BPL boxes; credit the boxes or fish instead")
        weight_kg = _dec(item['fulfilled_weight_kg'])

    if weight_kg <= 0:
        raise HTTPException(status_code=400, detail=f"{label}: no weight recorded for the credited target")

    buyer_price = item['buyer_price_per_lb']
    if buyer_price is not None and line.credit_per_lb > _dec(buyer_price):
        raise HTTPException(
            status_code=400,
            detail=f"{label}: credit ${line.credit_per_lb}/lb exceeds the sold price ${_dec(buyer_price):.2f}/lb",
        )
    vendor_price = _dec(item['vendor_price_per_kg'])
    net_price = vendor_price - _dec(item['commission_per_kg'])
    credit_per_kg = price_per_lb_to_per_kg(line.credit_per_lb)
    if credit_per_kg > net_price:
        raise HTTPException(
            status_code=400,
            detail=f"{label}: credit ${line.credit_per_lb}/lb (${credit_per_kg:.2f}/kg) "
                   f"exceeds the vendor price ${net_price:.2f}/kg",
        )

    return {
        'po_item_id': line.po_item_id,
        'bpl_item_id': bpl_item_id,
        'bpl_piece_id': line.bpl_piece_id,
        'weight_kg': weight_kg,
        'credit_per_lb': line.credit_per_lb,
        'credit_amount': (line.credit_per_lb * kg_to_lbs(weight_kg)).quantize(CENTS, rounding=ROUND_HALF_UP),
        'buyer_price_per_lb': buyer_price,
        'vendor_price_per_kg': vendor_price,
        'reason_code': line.reason_code,
        'notes': line.notes,
    }


def _credit_info(line: Optional[Dict], vendor_price_per_kg: Decimal) -> Optional[Dict]:
    """A credit line as the owner email shows it: everything per KG."""
    if not line:
        return None
    credit_per_kg = price_per_lb_to_per_kg(_dec(line['credit_per_lb']))
    return {
        'credit_per_kg': float(credit_per_kg.quantize(CENTS)),
        'final_price_per_kg': float((vendor_price_per_kg - credit_per_kg).quantize(CENTS)),
        'credit_amount': float(line['credit_amount']),
        'reason': REASON_LABELS.get(line['reason_code'], line['reason_code']),
    }


def _email_owner(resp: Dict) -> Dict:
    """Send the credit note (BPL + credit columns, all KG) to the owner. Never raises."""
    bpl = resp['bpls'][0] if resp['bpls'] else {}
    items = []
    note_invoice = Decimal('0')
    for item in resp['items']:
        if not item['credit_eligible'] and not item['credit_amount']:
            continue
        # The note shows the vendor price net of commission; commission itself is never shown
        vendor_price = _dec(item['vendor_price_per_kg']) - _dec(item['commission_per_kg'])
        net_invoice = (_dec(item['invoice_weight_kg']) * vendor_price).quantize(CENTS)
        note_invoice += net_invoice
        items.append({
            'fish_name': item['fish_name'], 'cut_name': item['cut_name'],
            'grade_name': item['grade_name'], 'fish_size': item['fish_size'],
            'vendor_price_per_kg': float(vendor_price),
            'invoice_weight_kg': float(item['invoice_weight_kg']),
            'vendor_invoice': float(net_invoice),
            'credit_amount': float(item['credit_amount']),
            'credit': _credit_info(item['credit'], vendor_price),
            'boxes': [{
                'box_number': box['box_number'],
                'num_pieces': box['num_pieces'] or len(box['pieces']),
                'net_weight_kg': float(box['net_weight_kg'] or 0),
                'weight_range_from_kg': float(box['weight_range_from_kg']) if box['weight_range_from_kg'] is not None else None,
                'weight_range_to_kg': float(box['weight_range_to_kg']) if box['weight_range_to_kg'] is not None else None,
                'credit': _credit_info(box['credit'], vendor_price),
                'pieces': [{
                    'piece_number': p['piece_number'],
                    'weight_kg': float(p['weight_kg']),
                    'credit': _credit_info(p['credit'], vendor_price),
                } for p in box['pieces']],
            } for box in item['boxes']],
        })

    totals = resp['totals']
    payload = {
        'owner_email': settings.owner_notification_email,
        'po_number': resp['po']['po_number'],
        'port_code': resp['po']['port_code'],
        'vendor_name': resp['po']['vendor_name'],
        'company_name': resp['po']['company_name'],
        'estimate_number': resp['po']['estimate_number'],
        'invoice_number': bpl.get('invoice_number'),
        'air_way_bill': bpl.get('air_way_bill'),
        'packed_date': str(bpl['packed_date']) if bpl.get('packed_date') else None,
        'expiry_date': str(bpl['expiry_date']) if bpl.get('expiry_date') else None,
        'total_boxes': sum(len(i['boxes']) for i in items),
        'notes': resp['credit']['notes'] if resp['credit'] else None,
        'submitted_by': resp['credit']['submitted_by'] if resp['credit'] else None,
        'items': items,
        'vendor_invoice': float(note_invoice),
        'credit_amount': float(totals['credit_amount']),
        'net_vendor_invoice': float(note_invoice - _dec(totals['credit_amount'])),
    }

    try:
        r = httpx.post(f"{settings.email_service_url}/email/credits/send-owner", json=payload, timeout=60.0)
        if r.status_code == 200 and r.json().get('success'):
            logger.info(f"Credit note for {payload['po_number']} emailed to owner")
            return {'sent': True, 'message': f"Credit note emailed to {settings.owner_notification_email}"}
        detail = r.json().get('detail', r.text) if r.headers.get('content-type', '').startswith('application/json') else r.text
        logger.error(f"Credit note email failed for {payload['po_number']}: {r.status_code} {detail}")
        return {'sent': False, 'message': f"Email failed: {detail}"}
    except Exception as e:
        logger.error(f"Credit note email error for {payload['po_number']}: {e}")
        return {'sent': False, 'message': f"Email failed: {e}"}


def _lock_credit(cur, po_id: int, expected_status: str):
    cur.execute(DatabaseQueries.CREDITS['get_for_update'], (po_id,))
    credit = cur.fetchone()
    if not credit:
        raise HTTPException(status_code=404, detail="No credit exists for this PO")
    if credit['status'] != expected_status:
        raise HTTPException(status_code=400, detail=f"Credit is '{credit['status']}', expected '{expected_status}'")
    return credit


@router.get("/po/{po_id}")
def get_po_credit(po_id: int):
    """
    PO header, BPL(s) as a box → fish tree grouped by PO item, any existing
    credit lines merged onto their targets, and invoice/credit totals.
    Works for any PO with a BPL, so it doubles as a read-only BPL view.
    """
    with get_conn() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                return _build_response(cur, po_id)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error fetching credit for PO {po_id}: {str(e)}")
            raise HTTPException(status_code=500, detail=str(e))


@router.put("/po/{po_id}")
def save_po_credit(po_id: int, request: SaveCreditRequest):
    """Save a draft credit: replaces all lines. Amounts are computed server-side."""
    with get_conn() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                ctx = _load_po_context(cur, po_id)
                if ctx['blocked_reason']:
                    raise HTTPException(status_code=400, detail=ctx['blocked_reason'])

                rows = [_resolve_line(ctx, line) for line in request.lines]
                targets = [(r['po_item_id'], r['bpl_item_id'], r['bpl_piece_id']) for r in rows]
                if len(set(targets)) != len(targets):
                    raise HTTPException(status_code=400, detail="The same fish, box or item is credited more than once")

                cur.execute(DatabaseQueries.CREDITS['insert'], (po_id, request.actor_name))
                credit = _lock_credit(cur, po_id, 'draft')

                cur.execute(DatabaseQueries.CREDITS['update_notes'], (request.notes, credit['id']))
                cur.execute(DatabaseQueries.CREDITS['delete_lines'], (credit['id'],))
                for r in rows:
                    cur.execute(
                        DatabaseQueries.CREDITS['insert_line'],
                        (credit['id'], r['po_item_id'], r['bpl_item_id'], r['bpl_piece_id'],
                         r['weight_kg'], r['credit_per_lb'], r['credit_amount'],
                         r['buyer_price_per_lb'], r['vendor_price_per_kg'],
                         r['reason_code'], r['notes'])
                    )

                conn.commit()
                logger.info(f"Saved draft credit {credit['id']} for PO {po_id} with {len(rows)} lines")
                return _build_response(cur, po_id)
        except HTTPException:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            logger.error(f"Error saving credit for PO {po_id}: {str(e)}")
            raise HTTPException(status_code=500, detail=str(e))


@router.delete("/po/{po_id}")
def delete_po_credit(po_id: int):
    """Discard a draft credit."""
    with get_conn() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                credit = _lock_credit(cur, po_id, 'draft')
                cur.execute(DatabaseQueries.CREDITS['delete'], (credit['id'],))
                conn.commit()
                logger.info(f"Deleted draft credit {credit['id']} for PO {po_id}")
                return {"success": True}
        except HTTPException:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            logger.error(f"Error deleting credit for PO {po_id}: {str(e)}")
            raise HTTPException(status_code=500, detail=str(e))


@router.post("/po/{po_id}/submit")
def submit_po_credit(po_id: int, request: CreditActionRequest):
    """Lock a draft credit (draft → submitted)."""
    with get_conn() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                credit = _lock_credit(cur, po_id, 'draft')
                cur.execute(DatabaseQueries.CREDITS['get_lines'], (credit['id'],))
                if not cur.fetchall():
                    raise HTTPException(status_code=400, detail="Add at least one credited fish before submitting")
                cur.execute(DatabaseQueries.CREDITS['submit'], (request.actor_name, credit['id']))
                conn.commit()
                logger.info(f"Submitted credit {credit['id']} for PO {po_id} by {request.actor_name}")
                resp = _build_response(cur, po_id)
        except HTTPException:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            logger.error(f"Error submitting credit for PO {po_id}: {str(e)}")
            raise HTTPException(status_code=500, detail=str(e))

    # Email after the DB connection is released. The credit stays submitted
    # even if the email fails; the UI offers a resend.
    resp['email'] = _email_owner(resp)
    return resp


@router.post("/po/{po_id}/reopen")
def reopen_po_credit(po_id: int, request: CreditActionRequest):
    """Unlock a submitted (not yet sent) credit for corrections (submitted → draft)."""
    with get_conn() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                credit = _lock_credit(cur, po_id, 'submitted')
                cur.execute(DatabaseQueries.CREDITS['reopen'], (credit['id'],))
                conn.commit()
                logger.info(f"Reopened credit {credit['id']} for PO {po_id} by {request.actor_name}")
                return _build_response(cur, po_id)
        except HTTPException:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            logger.error(f"Error reopening credit for PO {po_id}: {str(e)}")
            raise HTTPException(status_code=500, detail=str(e))


@router.post("/po/{po_id}/email")
def email_po_credit(po_id: int):
    """Re-send the credit note to the owner for a submitted credit."""
    with get_conn() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                resp = _build_response(cur, po_id)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error loading credit for PO {po_id}: {str(e)}")
            raise HTTPException(status_code=500, detail=str(e))
    if not resp['credit'] or resp['credit']['status'] == 'draft':
        raise HTTPException(status_code=400, detail="Submit the credit before emailing it")
    resp['email'] = _email_owner(resp)
    return resp
