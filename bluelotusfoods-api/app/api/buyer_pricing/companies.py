"""
Admin: buyer companies and their users.

Companies live in `company`; their users are rows in `buyers` (name, email,
phone, role). A company's ports (`company_ports`) decide which ports' vendor
quotes its buyers see in pricing. Deactivating keeps history (estimates, POs)
and hides the company/user from pricing and email lists.
"""
import re
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from psycopg2.extras import RealDictCursor
from pydantic import BaseModel, Field, field_validator
import logging

from app.db.db import get_conn
from app.db.queries import DatabaseQueries

logger = logging.getLogger(__name__)
router = APIRouter()

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
Q = DatabaseQueries.COMPANIES


def _clean(v: Optional[str]) -> Optional[str]:
    v = (v or '').strip()
    return v or None


def _normalize_phone(v: Optional[str]) -> Optional[str]:
    """Store phones as "+<code> <digits grouped by spaces>" - no dashes.
    The admin UI sends that format; this also cleans "+1-617-555-0111" or "(617) 555.0111"."""
    v = _clean(v)
    if not v:
        return None
    if re.search(r"[^\d\s+().-]", v):
        raise ValueError('Phone may contain only digits, spaces and a leading +')
    digits = re.sub(r"\D", "", v)
    if not 6 <= len(digits) <= 15:
        raise ValueError('Phone must have 6 to 15 digits')
    # Never invent a "+": digits without one may be a national number (area code first)
    return re.sub(r"\s*\+\s*", "+", re.sub(r"[\s().-]+", " ", v)).strip()


class CompanyIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    address: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=50)
    port_ids: List[int] = []
    active: bool = True

    @field_validator('phone')
    @classmethod
    def phone_format(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_phone(v)

    @field_validator('name')
    @classmethod
    def name_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError('Company name is required')
        return v.strip()


class CompanyUserIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    email: Optional[str] = Field(default=None, max_length=255)
    phone: Optional[str] = Field(default=None, max_length=50)
    role: Optional[str] = Field(default=None, max_length=100)
    is_email_enabled: bool = True
    active: bool = True

    @field_validator('name')
    @classmethod
    def name_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError('Name is required')
        return v.strip()

    @field_validator('phone')
    @classmethod
    def phone_format(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_phone(v)

    @field_validator('email')
    @classmethod
    def email_format(cls, v: Optional[str]) -> Optional[str]:
        v = _clean(v)
        if v and not EMAIL_RE.match(v):
            raise ValueError(f"'{v}' is not a valid email address")
        return v


def _list(cur) -> List[dict]:
    cur.execute(Q['list'])
    companies = {c['id']: {**c, 'users': [], 'ports': []} for c in cur.fetchall()}
    cur.execute(Q['list_users'])
    for u in cur.fetchall():
        if u['company_id'] in companies:
            companies[u['company_id']]['users'].append(dict(u))
    cur.execute(Q['list_ports'])
    for p in cur.fetchall():
        if p['company_id'] in companies:
            companies[p['company_id']]['ports'].append({'id': p['id'], 'code': p['code'], 'name': p['name']})
    return list(companies.values())


def _save_ports(cur, company_id: int, port_ids: List[int]):
    ids = sorted(set(port_ids))
    if ids:
        cur.execute(Q['valid_port_ids'], (ids,))
        valid = {r['id'] for r in cur.fetchall()}
        if valid != set(ids):
            raise HTTPException(status_code=400, detail=f"Unknown port id(s): {sorted(set(ids) - valid)}")
    cur.execute(Q['delete_ports'], (company_id,))
    for pid in ids:
        cur.execute(Q['insert_port'], (company_id, pid))


def _check_name(cur, name: str, company_id: int = 0):
    cur.execute(Q['find_by_name'], (name, company_id))
    if cur.fetchone():
        raise HTTPException(status_code=400, detail=f"A company named '{name}' already exists")


def _check_email(cur, company_id: int, email: Optional[str], user_id: int = 0):
    if not email:
        return
    cur.execute(Q['find_user_by_email'], (company_id, email, user_id))
    if cur.fetchone():
        raise HTTPException(status_code=400, detail=f"{email} is already a user of this company")


def _run(fn, action: str):
    """Run fn(cur) in a transaction and return the refreshed company list."""
    with get_conn() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                result = fn(cur)
                conn.commit()
                return {'success': True, **(result or {}), 'companies': _list(cur)}
        except HTTPException:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            logger.error(f"Error {action}: {e}")
            raise HTTPException(status_code=500, detail=str(e))


@router.get("")
def list_companies():
    """All companies (active first) with their users and ports."""
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            return {'success': True, 'companies': _list(cur)}


@router.post("")
def create_company(body: CompanyIn):
    def fn(cur):
        _check_name(cur, body.name)
        cur.execute(Q['insert'], (body.name, _clean(body.address), _clean(body.phone)))
        company_id = cur.fetchone()['id']
        _save_ports(cur, company_id, body.port_ids)
        logger.info(f"Created company {company_id} '{body.name}'")
        return {'company_id': company_id}
    return _run(fn, 'creating company')


@router.put("/{company_id}")
def update_company(company_id: int, body: CompanyIn):
    def fn(cur):
        _check_name(cur, body.name, company_id)
        cur.execute(Q['update'], (body.name, _clean(body.address), _clean(body.phone), body.active, company_id))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Company not found")
        _save_ports(cur, company_id, body.port_ids)
        return {'company_id': company_id}
    return _run(fn, f'updating company {company_id}')


@router.delete("/{company_id}")
def deactivate_company(company_id: int):
    """Soft delete: keeps estimates/POs, hides the company from pricing."""
    def fn(cur):
        cur.execute(Q['set_active'], (False, company_id))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Company not found")
    return _run(fn, f'deactivating company {company_id}')


@router.post("/{company_id}/users")
def create_company_user(company_id: int, body: CompanyUserIn):
    def fn(cur):
        _check_email(cur, company_id, body.email)
        try:
            cur.execute(Q['insert_user'], (body.name, company_id, body.email, _clean(body.phone),
                                           _clean(body.role), body.is_email_enabled))
        except Exception as e:
            if 'foreign key' in str(e).lower():
                raise HTTPException(status_code=404, detail="Company not found")
            raise
        return {'user_id': cur.fetchone()['id']}
    return _run(fn, f'adding user to company {company_id}')


@router.put("/{company_id}/users/{user_id}")
def update_company_user(company_id: int, user_id: int, body: CompanyUserIn):
    def fn(cur):
        _check_email(cur, company_id, body.email, user_id)
        cur.execute(Q['update_user'], (body.name, body.email, _clean(body.phone), _clean(body.role),
                                       body.active, body.is_email_enabled, user_id, company_id))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="User not found in this company")
        return {'user_id': user_id}
    return _run(fn, f'updating user {user_id}')


@router.delete("/{company_id}/users/{user_id}")
def deactivate_company_user(company_id: int, user_id: int):
    """Soft delete: the user stops appearing in pricing and estimate emails."""
    def fn(cur):
        cur.execute(Q['set_user_active'], (False, user_id, company_id))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="User not found in this company")
    return _run(fn, f'deactivating user {user_id}')
