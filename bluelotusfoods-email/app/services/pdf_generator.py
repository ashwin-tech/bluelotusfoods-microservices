"""
PDF generation service for buyer estimates
"""
import os
import html as _html
from datetime import datetime
from typing import Dict, List, Any
from decimal import Decimal
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter, A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image, PageBreak
from reportlab.platypus.doctemplate import PageTemplate, BaseDocTemplate, Frame
from reportlab.lib.enums import TA_CENTER, TA_RIGHT, TA_LEFT

# Logo path
LOGO_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'assets', 'BLF-Logo.png')

def esc(value) -> str:
    """Escape a value for safe use inside a ReportLab Paragraph (XML context)."""
    return _html.escape(str(value) if value is not None else '')

def add_page_footer(canvas, doc):
    """Add footer with page numbers and continuation notice"""
    canvas.saveState()
    page_num = canvas.getPageNumber()
    total_pages = getattr(doc, 'total_pages', 0)
    
    # Add company footer
    canvas.setFont('Helvetica', 8)
    canvas.setFillColor(colors.grey)
    footer_line1 = "Blue Lotus Foods LLC | 2552 W Walton St. | Chicago | Illinois | 60622 | U.S.A"
    footer_line2 = "sales@thebluelotusfoods.com | P: +1 312 684 5912"
    
    # Center the footer text
    canvas.drawCentredString(4.25*inch, 0.5*inch, footer_line1)
    canvas.drawCentredString(4.25*inch, 0.35*inch, footer_line2)
    
    # Add page number on the left
    text = f"Page {page_num}"
    canvas.setFont('Helvetica', 9)
    canvas.drawString(0.5*inch, 0.3*inch, text)
    
    # Add "Continued on next page →" if not the last page
    if total_pages > 0 and page_num < total_pages:
        canvas.setFont('Helvetica-Bold', 10)
        canvas.setFillColor(colors.HexColor('#0A3D5C'))
        canvas.drawRightString(7.5*inch, 0.3*inch, "Continued on next page →")
    
    canvas.restoreState()

def format_currency(value) -> str:
    """Format a value as currency"""
    if value is None:
        return "$0.00"
    if isinstance(value, Decimal):
        value = float(value)
    return f"${value:,.2f}"

def format_date(date_str) -> str:
    """Format a date string"""
    if not date_str:
        return "N/A"
    try:
        if isinstance(date_str, str):
            dt = datetime.strptime(date_str, "%Y-%m-%d")
        else:
            dt = date_str
        return dt.strftime("%B %d, %Y")
    except:
        return str(date_str)

def group_items_by_fish_cut_grade_port(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Group items by species/cut/grade/size/vendor, merging ports with identical price tiers.
    Sort: multi-port groups first, then by port string, then fish/cut/grade/size.
    Rows within a group are sorted by weight (offer_quantity) ascending."""
    from collections import defaultdict

    # Step 1: bucket by species/cut/grade/size/vendor/port
    by_port_key: Dict[str, list] = defaultdict(list)
    for item in items:
        fish_size = item.get('fish_size') or ''
        vendor_id = item.get('vendor_id', '')
        k = f"{item['fish_species_id']}|{item['cut_id']}|{item['grade_id']}|{fish_size}|{vendor_id}|{item['port_code']}"
        by_port_key[k].append(item)

    # Step 2: merge ports whose tier prices are identical
    display_groups: Dict[str, Any] = {}
    for port_items in by_port_key.values():
        first = port_items[0]
        fish_size = first.get('fish_size') or ''
        vendor_id = first.get('vendor_id', '')
        species_key = f"{first['fish_species_id']}|{first['cut_id']}|{first['grade_id']}|{fish_size}|{vendor_id}"
        price_fp = '~'.join(sorted(
            f"{float(i.get('fish_price', 0)):.4f}|{float(i.get('margin', 0)):.4f}|"
            f"{float(i.get('freight_price', 0)):.4f}|{float(i.get('tariff_percent', 0)):.4f}|"
            f"{float(i.get('clearing_charges', 0)):.4f}|{float(i.get('total_price', 0)):.4f}"
            for i in port_items
        ))
        group_key = f"{species_key}~~{price_fp}"
        if group_key not in display_groups:
            display_groups[group_key] = {
                'common_name': first['common_name'],
                'scientific_name': first.get('scientific_name', ''),
                'cut_name': first['cut_name'],
                'grade_name': first['grade_name'],
                'fish_size': first.get('fish_size'),
                'ports': [first['port_code']],
                'items': port_items,
            }
        else:
            display_groups[group_key]['ports'].append(first['port_code'])

    # Sort ports alphabetically and weight tiers ascending within each group
    for g in display_groups.values():
        g['ports'].sort()
        g['items'] = sorted(g['items'], key=lambda i: float(i.get('offer_quantity') or 0))

    # Sort groups: multi-port first → port string → fish → cut → grade → size
    def _sort_key(kv):
        g = kv[1]
        return (
            -len(g['ports']),
            ','.join(g['ports']),
            g['common_name'],
            g['cut_name'],
            g['grade_name'],
            g.get('fish_size') or '',
        )

    return dict(sorted(display_groups.items(), key=_sort_key))

def format_fish_size(size: str) -> str:
    """Format fish size with lbs+ suffix"""
    if not size:
        return ''
    # If size has a range (contains "-"), add "lbs+" to both numbers
    if '-' in size:
        parts = size.split('-')
        return f"{parts[0]}lbs+ - {parts[1]}lbs+"
    # If size already has a plus, replace it with "lbs+"
    elif '+' in size:
        return f"{size.replace('+', '')}lbs+"
    # Otherwise just add "lbs+"
    else:
        return f"{size}lbs+"

def generate_estimate_pdf(estimate_data: Dict[str, Any], items: List[Dict[str, Any]]) -> bytes:
    """
    Generate a PDF for a buyer estimate using ReportLab
    
    Args:
        estimate_data: Estimate details (estimate_number, company_name, buyer_names, etc.)
        items: List of estimate items with pricing details
    
    Returns:
        bytes: PDF content as bytes
    """
    import io
    
    # Create PDF document in memory
    buffer = io.BytesIO()
    doc = BaseDocTemplate(buffer, pagesize=letter,
                         rightMargin=0.5*inch, leftMargin=0.5*inch,
                         topMargin=0.5*inch, bottomMargin=0.9*inch)
    
    # Create frame and page template
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id='normal')
    template = PageTemplate(id='main', frames=frame, onPage=add_page_footer)
    doc.addPageTemplates([template])
    
    # Container for the 'Flowable' objects
    elements = []
    
    # Create header banner with logo, company name, and title
    if os.path.exists(LOGO_PATH):
        # Create a table for the header banner
        logo_img = Image(LOGO_PATH, width=0.8*inch, height=0.8*inch)
        
        header_data = [[
            logo_img,
            Paragraph("<b>Blue Lotus Foods LLC</b>", ParagraphStyle(
                'BannerCenter',
                fontSize=18,
                textColor=colors.white,
                alignment=TA_CENTER,
            )),
            Paragraph("<b>Product Pricing</b>", ParagraphStyle(
                'BannerRight',
                fontSize=14,
                textColor=colors.white,
                alignment=TA_RIGHT,
            ))
        ]]
        
        header_table = Table(header_data, colWidths=[1.5*inch, 4*inch, 2*inch])
        header_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#0A3D5C')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (0, 0), 10),
            ('RIGHTPADDING', (-1, 0), (-1, 0), 10),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]))
        elements.append(header_table)
        elements.append(Spacer(1, 0.15*inch))
    
    # Define styles
    styles = getSampleStyleSheet()
    heading_style = ParagraphStyle(
        'CustomHeading',
        parent=styles['Heading2'],
        fontSize=12,
        textColor=colors.white,
        backColor=colors.HexColor('#0A3D5C'),
        spaceAfter=6,
        spaceBefore=12,
    )
    
    # Add estimate information
    info_data = [
        ['Estimate #:', estimate_data.get('estimate_number', 'N/A'), 'Date:', format_date(estimate_data.get('estimate_date'))],
        ['Company:', estimate_data.get('company_name', 'N/A'), 'Delivery:', f"{format_date(estimate_data.get('delivery_date_from'))} - {format_date(estimate_data.get('delivery_date_to'))}"],
        ['Buyers:', estimate_data.get('buyer_names', 'N/A'), '', ''],
    ]
    
    info_table = Table(info_data, colWidths=[1*inch, 2.5*inch, 1*inch, 2.5*inch])
    info_table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
        ('FONTNAME', (2, 0), (2, -1), 'Helvetica-Bold'),
        ('TEXTCOLOR', (0, 0), (0, -1), colors.HexColor('#0A3D5C')),
        ('TEXTCOLOR', (2, 0), (2, -1), colors.HexColor('#0A3D5C')),
        ('FONTSIZE', (0, 0), (-1, -1), 10),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 0.15*inch))
    
    # Add introductory text
    intro_style = ParagraphStyle(
        'IntroText',
        parent=styles['Normal'],
        fontSize=10,
        textColor=colors.black,
        spaceAfter=4,
        alignment=TA_LEFT,
        leading=14,
    )
    
    intro_text = """We are delighted to furnish you with the pricing information and pertinent details for the product 
    mentioned below. We kindly request your prompt confirmation of the order today, enabling us to 
    arrange delivery on the specified date mentioned above."""
    
    note_style = ParagraphStyle(
        'NoteText',
        parent=styles['Normal'],
        fontSize=9,
        textColor=colors.HexColor('#4a5568'),
        spaceAfter=8,
        alignment=TA_LEFT,
        leading=12,
    )
    
    note_text = """<b>Note:</b> The prices provided are estimates only. Tariff and clearing charges may vary depending on the 
    catch, and freight charges are subject to change based on route and market demand."""
    
    elements.append(Paragraph(intro_text, intro_style))
    elements.append(Spacer(1, 0.05*inch))
    elements.append(Paragraph(note_text, note_style))
    elements.append(Spacer(1, 0.15*inch))
    
    # Group items
    grouped_items = group_items_by_fish_cut_grade_port(items)
    
    # Wrapping style for the port list so long lists flow onto extra lines
    # instead of overflowing the banner
    banner_ports_style = ParagraphStyle(
        'BannerPorts',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=10,
        leading=12,
        textColor=colors.white,
    )

    # Add grouped items tables
    for group_key, group_data in grouped_items.items():
        ports_label = Paragraph(esc(', '.join(group_data['ports'])), banner_ports_style)
        # Create info table with fish details; Port gets its own full-width row
        fish_info_data = [
            ['Common Name:', group_data['common_name'], 'Scientific Name:', group_data.get('scientific_name', 'N/A')],
            ['Grade/Cut:', f"{esc(group_data['grade_name'])} / {esc(group_data['cut_name'])}", 'Size:', format_fish_size(group_data.get('fish_size')) if group_data.get('fish_size') else 'N/A'],
            ['Port:', ports_label, '', ''],
        ]

        fish_info_table = Table(fish_info_data, colWidths=[1.2*inch, 1.8*inch, 1.3*inch, 3.2*inch])
        fish_info_table.setStyle(TableStyle([
            ('SPAN', (1, 2), (3, 2)),
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#0A3D5C')),
            ('TEXTCOLOR', (0, 0), (-1, -1), colors.white),
            ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
            ('FONTNAME', (2, 0), (2, -1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 10),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ]))
        elements.append(fish_info_table)
        elements.append(Spacer(1, 0.1*inch))
        
        # Remove the separate port text since it's now in the table
        
        # Table header
        table_data = [
            ['Weight (LBS)', 'Fish Price (incl. Tariff)', 'Freight', 'Clearing', 'Total Price']
        ]
        
        # Add items
        for item in group_data['items']:
            # Calculate fish price including tariff (hide margin from buyer)
            fish_price = float(item.get('fish_price', 0))
            margin = float(item.get('margin', 0))
            tariff_percent = float(item.get('tariff_percent', 0))
            
            markup_fish_price = fish_price + margin
            tariff_amount = (markup_fish_price * tariff_percent) / 100
            fish_price_with_tariff = markup_fish_price + tariff_amount
            
            table_data.append([
                f"{item.get('offer_quantity', 0):,.0f}",
                format_currency(fish_price_with_tariff),
                format_currency(item.get('freight_price', 0)),
                format_currency(item.get('clearing_charges', 0)),
                format_currency(item.get('total_price', 0))
            ])
        
        # Create table
        item_table = Table(table_data, colWidths=[1.5*inch, 1.5*inch, 1.2*inch, 1.2*inch, 1.2*inch])
        item_table.setStyle(TableStyle([
            # Header row
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e5e7eb')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.black),
            ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), 9),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 4),
            ('TOPPADDING', (0, 0), (-1, 0), 4),
            
            # Data rows
            ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
            ('FONTSIZE', (0, 1), (-1, -1), 9),
            ('ALIGN', (1, 1), (-1, -1), 'RIGHT'),
            ('ALIGN', (0, 1), (0, -1), 'LEFT'),
            ('TOPPADDING', (0, 1), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 1), (-1, -1), 4),
            
            # Grid
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#d1d5db')),
            ('BOX', (0, 0), (-1, -1), 1, colors.HexColor('#d1d5db')),
        ]))
        elements.append(item_table)
        elements.append(Spacer(1, 0.15*inch))
    
    # Build PDF twice: first to get page count, second to add continuation markers
    # First build to get total pages
    doc.build(elements)
    
    # Get PDF bytes from buffer
    pdf_bytes = buffer.getvalue()
    buffer.close()
    
    return pdf_bytes

def get_pdf_filename(estimate_number: str) -> str:
    """
    Get the PDF filename for an estimate
    
    Args:
        estimate_number: The estimate number
    
    Returns:
        str: The PDF filename
    """
    date_str = datetime.now().strftime('%Y-%m-%d')
    return f"{date_str}-BLF-Pricing-{estimate_number}.pdf"


def _section_bar(markup: str, width: float, color: str = '#0A3D5C', font_size: int = 12) -> Table:
    """Full-width colored bar with white text. A one-cell table (not a Paragraph backColor)
    so the bar always surrounds the text and long text wraps inside it."""
    bar = Table([[Paragraph(markup, ParagraphStyle(
        f'Bar{font_size}', fontSize=font_size, leading=font_size + 3, textColor=colors.white))]],
        colWidths=[width])
    bar.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(color)),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]))
    return bar


def generate_vendor_quote_pdf(quote_data: dict) -> bytes:
    """
    Generate PDF for vendor quote confirmation
    
    Args:
        quote_data: Dictionary containing vendor quote details
        
    Returns:
        bytes: PDF content as bytes
    """
    import io
    from reportlab.platypus import PageBreak
    
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter,
                           rightMargin=0.5*inch, leftMargin=0.5*inch,
                           topMargin=0.5*inch, bottomMargin=0.9*inch)
    
    elements = []
    styles = getSampleStyleSheet()
    page_width = 7.5*inch
    header_cell = ParagraphStyle('QuoteHeadCell', fontSize=9, leading=11, fontName='Helvetica-Bold',
                                 textColor=colors.HexColor('#0A3D5C'), alignment=TA_CENTER)
    # Light blue table theme: pale header row, soft gridlines, alternating rows
    th_bg, grid_c, alt_row = colors.HexColor('#DBEAFE'), colors.HexColor('#BFDBFE'), colors.HexColor('#F0F7FF')

    # Header with logo
    if os.path.exists(LOGO_PATH):
        logo_img = Image(LOGO_PATH, width=0.8*inch, height=0.8*inch)
        header_data = [[
            logo_img,
            Paragraph("<b>Blue Lotus Foods LLC</b>", ParagraphStyle(
                'BannerCenter',
                fontSize=18,
                leading=22,
                textColor=colors.white,
                alignment=TA_CENTER,
            )),
            Paragraph("<b>Quote Confirmation</b>", ParagraphStyle(
                'BannerRight',
                fontSize=14,
                leading=17,
                textColor=colors.white,
                alignment=TA_RIGHT,
            ))
        ]]

        header_table = Table(header_data, colWidths=[1.3*inch, 3.9*inch, 2.3*inch])
        header_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#0A3D5C')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (0, 0), 10),
            ('RIGHTPADDING', (-1, 0), (-1, 0), 10),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]))
        elements.append(header_table)
        elements.append(Spacer(1, 0.15*inch))
    
    # Quote Information - Paragraph cells so long values (e.g. several fish types) wrap
    # inside their column instead of running into the next label
    label_style = ParagraphStyle('InfoLabel', fontSize=10, leading=13, fontName='Helvetica-Bold', textColor=colors.HexColor('#0A3D5C'))
    value_style = ParagraphStyle('InfoValue', fontSize=10, leading=13)
    info_rows = [
        ('Quote ID:', quote_data['quote_id'], 'Vendor:', quote_data['vendor_name']),
        ('Fish Type:', quote_data['fish_type'], 'Country:', quote_data['country_of_origin']),
        ('Valid Until:', format_date(quote_data['quote_valid_till']), 'Vendor Code:', quote_data['vendor_code']),
    ]
    info_data = [[Paragraph(esc(l1), label_style), Paragraph(esc(v1), value_style),
                  Paragraph(esc(l2), label_style), Paragraph(esc(v2), value_style)]
                 for l1, v1, l2, v2 in info_rows]

    info_table = Table(info_data, colWidths=[1*inch, 2.65*inch, 1.15*inch, 2.7*inch])
    info_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 0.2*inch))
    
    # Destinations
    if quote_data.get('destinations'):
        elements.append(_section_bar("<b>DESTINATIONS & LOGISTICS</b>", page_width))
        elements.append(Spacer(1, 0.08*inch))

        dest_cell = ParagraphStyle('DestCell', fontSize=9, leading=11, alignment=TA_CENTER)
        dest_header = ['Destination', 'Airfreight/Kg', 'Arrival Date', 'Min Weight (kg)', 'Max Weight (kg)']
        dest_data = [[Paragraph(h, header_cell) for h in dest_header]]

        for dest in quote_data['destinations']:
            dest_data.append([Paragraph(esc(v), dest_cell) for v in (
                dest['destination'],
                f"${dest['airfreight_per_kg']}",
                dest['arrival_date'],
                dest['min_weight'],
                dest['max_weight'],
            )])

        dest_table = Table(dest_data, colWidths=[2.3*inch, 1.3*inch, 1.3*inch, 1.3*inch, 1.3*inch], repeatRows=1)
        dest_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), th_bg),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('GRID', (0, 0), (-1, -1), 0.5, grid_c),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, alt_row])
        ]))
        elements.append(dest_table)
        elements.append(Spacer(1, 0.2*inch))
    
    # Products
    if quote_data.get('sizes'):
        elements.append(_section_bar("<b>PRODUCTS & PRICING</b>", page_width))
        elements.append(Spacer(1, 0.08*inch))

        # Use Paragraph style for wrapping cells
        cell_style = ParagraphStyle('CellWrap', fontSize=9, leading=11)
        cell_style_center = ParagraphStyle('CellWrapCenter', fontSize=9, leading=11, alignment=TA_CENTER)

        prod_header = ['Fish Type', 'Cut', 'Grade', 'Weight Range', 'Price/Kg', 'Commission/Kg', 'Quantity']
        prod_data = [[Paragraph(h, header_cell) for h in prod_header]]

        for size in quote_data['sizes']:
            commission = float(size.get('commission_per_kg') or 0)
            prod_data.append([
                Paragraph(esc(size['fish_type']), cell_style),
                Paragraph(esc(size['cut_name']), cell_style_center),
                Paragraph(esc(size['grade_name']), cell_style_center),
                Paragraph(esc(size['weight_range']), cell_style_center),
                Paragraph(f"${float(size['price_per_kg']):.2f}", cell_style_center),
                Paragraph(f"${commission:.2f}", cell_style_center),
                Paragraph(esc(size['quantity']), cell_style_center)
            ])

        prod_table = Table(prod_data, colWidths=[1.65*inch, 1*inch, 0.75*inch, 1*inch, 0.95*inch, 1.2*inch, 0.95*inch], repeatRows=1)
        prod_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), th_bg),
            ('TOPPADDING', (0, 0), (-1, 0), 6),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 6),
            ('TOPPADDING', (0, 1), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 1), (-1, -1), 6),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.5, grid_c),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, alt_row])
        ]))
        elements.append(prod_table)
    
    # ── QUOTE SUMMARY (per-destination pricing breakdown) ──
    destinations = quote_data.get('destinations', [])
    sizes = quote_data.get('sizes', [])
    
    if destinations and sizes:
        elements.append(Spacer(1, 0.25*inch))
        elements.append(_section_bar("<b>QUOTE SUMMARY</b>", page_width))
        
        cell_normal = ParagraphStyle('SumCellNormal', fontSize=9, leading=11)
        cell_center = ParagraphStyle('SumCellCenter', fontSize=9, leading=11, alignment=TA_CENTER)
        cell_right = ParagraphStyle('SumCellRight', fontSize=9, leading=11, alignment=TA_RIGHT)
        cell_right_bold = ParagraphStyle('SumCellRightBold', fontSize=9, leading=11, alignment=TA_RIGHT, fontName='Helvetica-Bold', textColor=colors.HexColor('#1e40af'))
        
        # Group destinations by airfreight_per_kg so same-price ports share one section
        from collections import defaultdict
        groups = defaultdict(list)
        for dest in destinations:
            rate = float(dest.get('airfreight_per_kg', 0))
            groups[rate].append(dest)

        for airfreight, group_dests in groups.items():
            port_names = ', '.join(d.get('destination', '') for d in group_dests)

            # Build arrival label: group ports by date, format as "PORT1, PORT2: date"
            date_to_ports = defaultdict(list)
            for d in group_dests:
                if d.get('arrival_date'):
                    date_to_ports[d['arrival_date']].append(d.get('destination', ''))
            if date_to_ports:
                arrival_parts = [f"{esc(', '.join(ports))}: {esc(dt)}" for dt, ports in date_to_ports.items()]
                arrival_str = ', '.join(arrival_parts)
                dest_label = f"<b>Port</b> : Arrival Date - {arrival_str}"
            else:
                dest_label = f"<b>Port</b>"

            # Weight range note (only if any dest in group has min/max)
            wt_parts = [
                esc(f"{d.get('destination')}: {d.get('min_weight')}-{d.get('max_weight')} kg")
                for d in group_dests if d.get('min_weight') and d.get('max_weight')
            ]
            if wt_parts:
                dest_label += f"  |  Weight: {', '.join(wt_parts)}"

            elements.append(Spacer(1, 0.1*inch))
            elements.append(_section_bar(dest_label, page_width, color='#2563EB', font_size=10))
            elements.append(Spacer(1, 0.05*inch))

            # Table: Fish | Cut | Grade | Wt Range | Airfreight/kg | Price/kg | Total/kg
            sum_header = ['Fish', 'Cut', 'Grade', 'Wt/Fish (kg)', 'Airfreight/kg', 'Price/kg', 'Total/kg']
            sum_data = [[Paragraph(h, header_cell) for h in sum_header]]

            for size in sizes:
                price_per_kg = float(size.get('price_per_kg', 0))
                total_per_kg = airfreight + price_per_kg
                sum_data.append([
                    Paragraph(esc(size.get('fish_type', '-')), cell_normal),
                    Paragraph(esc(size.get('cut_name', '-')), cell_center),
                    Paragraph(esc(size.get('grade_name', '-')), cell_center),
                    Paragraph(esc(size.get('weight_range', '-')), cell_center),
                    Paragraph(f"${airfreight:.2f}", cell_right),
                    Paragraph(f"${price_per_kg:.2f}", cell_right),
                    Paragraph(f"${total_per_kg:.2f}", cell_right_bold),
                ])

            sum_table = Table(sum_data, colWidths=[1.7*inch, 1*inch, 0.8*inch, 1*inch, 1.1*inch, 0.95*inch, 0.95*inch], repeatRows=1)
            sum_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), th_bg),
                ('TOPPADDING', (0, 0), (-1, 0), 6),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 6),
                ('TOPPADDING', (0, 1), (-1, -1), 5),
                ('BOTTOMPADDING', (0, 1), (-1, -1), 5),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('GRID', (0, 0), (-1, -1), 0.5, grid_c),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, alt_row]),
            ]))
            elements.append(sum_table)
    
    # Notes
    if quote_data.get('notes'):
        elements.append(Spacer(1, 0.2*inch))
        elements.append(Paragraph("<b>Notes:</b>", styles['Heading3']))
        elements.append(Paragraph(esc(quote_data['notes']), styles['Normal']))
    
    # Build PDF
    doc.build(elements)
    pdf_bytes = buffer.getvalue()
    buffer.close()
    
    return pdf_bytes


# ═══════════════════════════════════════════════════════════
# BPL PDF GENERATORS
# ═══════════════════════════════════════════════════════════


def generate_bpl_owner_pdf(bpl_data: Dict[str, Any]) -> bytes:
    """
    Generate a Blue Lotus branded BPL PDF for the owner.
    Includes logo, header banner, shipment info, and box details.
    """
    import io

    buffer = io.BytesIO()
    doc = BaseDocTemplate(buffer, pagesize=letter,
                         rightMargin=0.5*inch, leftMargin=0.5*inch,
                         topMargin=0.5*inch, bottomMargin=0.9*inch)

    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id='normal')
    template = PageTemplate(id='main', frames=frame, onPage=add_page_footer)
    doc.addPageTemplates([template])

    elements = []
    styles = getSampleStyleSheet()
    brand = colors.HexColor('#0A3D5C')

    _build_bpl_owner_header(elements, bpl_data, brand, 'Detailed BPL')

    # ── Box details per PO item ──
    _build_bpl_box_tables(elements, bpl_data, styles, brand, owner_mode=True)

    # ── Notes ──
    notes = bpl_data.get('notes')
    if notes:
        elements.append(Spacer(1, 0.15*inch))
        elements.append(Paragraph("<b>Notes:</b>", styles['Normal']))
        elements.append(Paragraph(esc(notes), styles['Normal']))

    doc.build(elements)
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes


def generate_bpl_vendor_pdf(bpl_data: Dict[str, Any]) -> bytes:
    """
    Generate a plain BPL PDF for the vendor.
    Includes vendor name/details, shipment info, and box details - no BLF branding.
    """
    import io

    buffer = io.BytesIO()
    doc = BaseDocTemplate(buffer, pagesize=letter,
                         rightMargin=0.5*inch, leftMargin=0.5*inch,
                         topMargin=0.5*inch, bottomMargin=0.7*inch)

    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id='normal')
    doc.addPageTemplates([PageTemplate(id='main', frames=frame)])

    elements = []
    styles = getSampleStyleSheet()
    dark = colors.HexColor('#1e293b')

    # ── Title ──
    elements.append(Paragraph(
        "<b>Box Packaging List</b>",
        ParagraphStyle('BPLTitle', fontSize=18, textColor=dark, alignment=TA_CENTER, spaceAfter=8)))
    elements.append(Spacer(1, 0.1*inch))

    # ── Vendor info ──
    vendor_name = bpl_data.get('vendor_name', 'N/A')
    vendor_country = bpl_data.get('vendor_country', '')
    vendor_email = bpl_data.get('vendor_email', '')

    vendor_lines = [f"<b>{esc(vendor_name)}</b>"]
    if vendor_country:
        vendor_lines.append(esc(vendor_country))
    if vendor_email:
        vendor_lines.append(esc(vendor_email))

    elements.append(Paragraph("<br/>".join(vendor_lines), ParagraphStyle(
        'VendorInfo', fontSize=11, textColor=dark, spaceAfter=10)))
    elements.append(Spacer(1, 0.05*inch))

    # ── Shipment info grid ──
    po_number = bpl_data.get('po_number', 'N/A')
    invoice_number = bpl_data.get('invoice_number') or 'N/A'
    air_way_bill = bpl_data.get('air_way_bill') or 'N/A'
    packed_date = format_date(bpl_data.get('packed_date')) if bpl_data.get('packed_date') else 'N/A'
    expiry_date = format_date(bpl_data.get('expiry_date')) if bpl_data.get('expiry_date') else 'N/A'
    port_code = bpl_data.get('port_code', 'N/A')
    total_boxes = bpl_data.get('total_boxes', 0)

    info_data = [
        ['PO #:', po_number, 'Port:', port_code],
        ['Invoice #:', invoice_number, 'Total Boxes:', str(total_boxes)],
        ['Air Way Bill #:', air_way_bill, '', ''],
        ['Packed Date:', packed_date, 'Expiry Date:', expiry_date],
    ]
    info_table = Table(info_data, colWidths=[1.1*inch, 2.4*inch, 1.1*inch, 2.4*inch])
    info_table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
        ('FONTNAME', (2, 0), (2, -1), 'Helvetica-Bold'),
        ('TEXTCOLOR', (0, 0), (0, -1), dark),
        ('TEXTCOLOR', (2, 0), (2, -1), dark),
        ('FONTSIZE', (0, 0), (-1, -1), 10),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 0.2*inch))

    # ── Box details per PO item ──
    _build_bpl_box_tables(elements, bpl_data, styles, dark)

    # ── Notes ──
    notes = bpl_data.get('notes')
    if notes:
        elements.append(Spacer(1, 0.15*inch))
        elements.append(Paragraph("<b>Notes:</b>", styles['Normal']))
        elements.append(Paragraph(esc(notes), styles['Normal']))

    doc.build(elements)
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes


def _build_bpl_owner_header(elements, bpl_data: Dict[str, Any], brand, title: str, extra_rows=None):
    """Shared owner header: Blue Lotus banner (logo + title) and the BPL shipment grid.
    Used by the detailed BPL and the buyer credit note. extra_rows are prepended to the grid."""
    # ── Header banner with logo ──
    if os.path.exists(LOGO_PATH):
        logo_img = Image(LOGO_PATH, width=0.8*inch, height=0.8*inch)
        header_data = [[
            logo_img,
            Paragraph("<b>Blue Lotus Foods LLC</b>", ParagraphStyle(
                'BannerLeft', fontSize=18, textColor=colors.white, alignment=TA_LEFT)),
            Paragraph(f"<b>{esc(title)}</b>", ParagraphStyle(
                'BannerRight', fontSize=14, textColor=colors.white, alignment=TA_RIGHT)),
        ]]
        header_table = Table(header_data, colWidths=[1.0*inch, 4.2*inch, 2.3*inch])
        header_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), brand),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (0, 0), 10),
            ('RIGHTPADDING', (-1, 0), (-1, 0), 10),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]))
        elements.append(header_table)
        elements.append(Spacer(1, 0.15*inch))

    # ── Shipment info grid ──
    po_number = bpl_data.get('po_number', 'N/A')
    invoice_number = bpl_data.get('invoice_number') or 'N/A'
    air_way_bill = bpl_data.get('air_way_bill') or 'N/A'
    packed_date = format_date(bpl_data.get('packed_date')) if bpl_data.get('packed_date') else 'N/A'
    expiry_date = format_date(bpl_data.get('expiry_date')) if bpl_data.get('expiry_date') else 'N/A'
    port_code = bpl_data.get('port_code', 'N/A')
    total_boxes = bpl_data.get('total_boxes', 0)

    info_data = list(extra_rows or []) + [
        ['PO #:', po_number, 'Port:', port_code],
        ['Invoice #:', invoice_number, 'Total Boxes:', str(total_boxes)],
        ['Air Way Bill #:', air_way_bill, '', ''],
        ['Packed Date:', packed_date, 'Expiry Date:', expiry_date],
    ]
    info_table = Table(info_data, colWidths=[1.1*inch, 2.4*inch, 1.1*inch, 2.4*inch])
    info_table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
        ('FONTNAME', (2, 0), (2, -1), 'Helvetica-Bold'),
        ('TEXTCOLOR', (0, 0), (0, -1), brand),
        ('TEXTCOLOR', (2, 0), (2, -1), brand),
        ('FONTSIZE', (0, 0), (-1, -1), 10),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 0.2*inch))


def _fmt_weight_range(from_kg: float, to_kg: float) -> str:
    """Convert a kg range to a display string.
    If the lb value is < 1 → display in oz (rounded to nearest whole oz).
    If >= 1 lb → round to nearest 0.5 lb.
    """
    def kg_to_display(kg: float) -> str:
        lbs = kg * 2.205
        if lbs < 1.0:
            return f"{round(lbs * 16)}oz"
        rounded = round(lbs * 2) / 2
        return f"{rounded:.1f}lbs"
    return f"{kg_to_display(from_kg)} - {kg_to_display(to_kg)}"


def _build_bpl_box_tables(elements, bpl_data: Dict[str, Any], styles, accent_color, owner_mode=False):
    """Shared helper: build box detail tables grouped by PO item.
    owner_mode=True  → no size in banner, stacked weights, LBS columns, summary table
    owner_mode=False → includes size, comma-sep weights, KG only, no summary
    """
    KG_TO_LBS = 2.205
    items = bpl_data.get('items', [])

    # Collect per-item totals for the summary table (owner only)
    summary_rows = []  # list of (label, total_kg, total_lbs)

    for item in items:
        fish_label = esc(item.get('fish_name', ''))
        cut_label = esc(item.get('cut_name', ''))
        grade_label = esc(item.get('grade_name', ''))
        size_label = esc(item.get('fish_size') or '')

        sub_header_text = f"{fish_label} · {cut_label} · {grade_label}"
        if not owner_mode and size_label:
            sub_header_text += f" · {size_label}"

        # Sub-header bar
        sh_data = [[Paragraph(f"<b>{sub_header_text}</b>", ParagraphStyle(
            'ItemSub', fontSize=10, textColor=colors.white))]]
        sh_table = Table(sh_data, colWidths=[7.5*inch])
        sh_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), accent_color),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        elements.append(sh_table)

        if owner_mode:
            elements.append(Spacer(1, 0.08*inch))

        boxes = item.get('boxes', [])
        if not boxes:
            elements.append(Paragraph("No boxes", styles['Normal']))
            elements.append(Spacer(1, 0.1*inch))
            if owner_mode:
                summary_rows.append((sub_header_text, 0.0, 0.0))
            continue

        item_total_kg = 0.0
        item_total_lbs = 0.0

        if owner_mode:
            # ── Owner: 6 columns, stacked weights, LBS ──
            table_data = [['Box #', '# Pcs', 'Individual Wt (KG)', 'Individual Wt (LBS)',
                            'Total Wt (KG)', 'Total Wt (LBS)']]

            for box in boxes:
                pieces = box.get('pieces', [])
                from_kg = box.get('weight_range_from_kg')
                to_kg = box.get('weight_range_to_kg')
                if pieces:
                    kg_lines = '<br/>'.join(
                        [f"Pc{p['piece_number']}: {float(p['weight_kg']):.1f}" for p in pieces])
                    lbs_lines = '<br/>'.join(
                        [f"Pc{p['piece_number']}: {float(p['weight_kg']) * KG_TO_LBS:.1f}" for p in pieces])
                elif from_kg is not None and to_kg is not None:
                    kg_lines = f"From: {float(from_kg):.3f}<br/>To: {float(to_kg):.3f}"
                    lbs_lines = _fmt_weight_range(float(from_kg), float(to_kg))
                else:
                    kg_lines = '-'
                    lbs_lines = '-'

                box_total_kg = sum(float(p['weight_kg']) for p in pieces) if pieces else float(box.get('net_weight_kg', 0))
                box_total_lbs = box_total_kg * KG_TO_LBS
                item_total_kg += box_total_kg
                item_total_lbs += box_total_lbs

                piece_style = ParagraphStyle('PieceCell', fontSize=8, leading=11)
                table_data.append([
                    str(box.get('box_number', '')),
                    str(box.get('num_pieces', len(pieces))),
                    Paragraph(kg_lines, piece_style),
                    Paragraph(lbs_lines, piece_style),
                    f"{box_total_kg:.1f}",
                    f"{box_total_lbs:.1f}",
                ])

            # Totals row
            table_data.append(['', '', '', '',
                               f"{item_total_kg:.1f}", f"{item_total_lbs:.1f}"])

            t = Table(table_data, colWidths=[0.55*inch, 0.55*inch, 1.8*inch, 1.8*inch, 1.0*inch, 1.0*inch])
            t.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 9),
                ('GRID', (0, 0), (-1, -2), 0.5, colors.HexColor('#D1D5DB')),
                ('LINEABOVE', (0, -1), (-1, -1), 1, accent_color),
                ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
                ('ALIGN', (0, 0), (1, -1), 'CENTER'),
                ('ALIGN', (4, 0), (5, -1), 'RIGHT'),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ]))

        else:
            # ── Vendor: 4 columns, comma-sep weights, KG only ──
            table_data = [['Box #', '# Pieces', 'Individual Weights (KG)', 'Total Wt (KG)']]

            for box in boxes:
                pieces = box.get('pieces', [])
                from_kg = box.get('weight_range_from_kg')
                to_kg = box.get('weight_range_to_kg')
                if pieces:
                    piece_weights = [f"Pc{p['piece_number']}: {float(p['weight_kg']):.1f}" for p in pieces]
                    piece_str = ', '.join(piece_weights)
                elif from_kg is not None and to_kg is not None:
                    piece_str = f"From: {float(from_kg):.3f} / To: {float(to_kg):.3f}"
                else:
                    piece_str = '-'
                box_total_kg = sum(float(p['weight_kg']) for p in pieces) if pieces else float(box.get('net_weight_kg', 0))
                item_total_kg += box_total_kg

                table_data.append([
                    str(box.get('box_number', '')),
                    str(box.get('num_pieces', len(pieces))),
                    Paragraph(piece_str, ParagraphStyle('PieceCell', fontSize=9, leading=12)),
                    f"{box_total_kg:.1f}",
                ])

            # Totals row
            table_data.append(['', '', '', f"{item_total_kg:.1f}"])

            t = Table(table_data, colWidths=[0.7*inch, 0.8*inch, 4.2*inch, 1.2*inch])
            t.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 9),
                ('GRID', (0, 0), (-1, -2), 0.5, colors.HexColor('#D1D5DB')),
                ('LINEABOVE', (0, -1), (-1, -1), 1, accent_color),
                ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
                ('ALIGN', (0, 0), (1, -1), 'CENTER'),
                ('ALIGN', (3, 0), (3, -1), 'RIGHT'),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ]))

        elements.append(t)
        elements.append(Spacer(1, 0.15*inch))

        if owner_mode:
            item_total_lbs = item_total_kg * KG_TO_LBS if item_total_lbs == 0 else item_total_lbs
            summary_rows.append((sub_header_text, item_total_kg, item_total_lbs))

    # ── Summary table at the end (owner only) ──
    if owner_mode and summary_rows:
        elements.append(Spacer(1, 0.1*inch))

        # Header row
        sum_data = [['', 'Wt (KG)', 'Wt (LBS)']]

        grand_kg = 0.0
        grand_lbs = 0.0
        for label, kg, lbs in summary_rows:
            sum_data.append([label, f"{kg:,.1f}", f"{lbs:,.1f}"])
            grand_kg += kg
            grand_lbs += lbs

        # Grand total row
        sum_data.append([Paragraph("<b>Grand Total</b>", ParagraphStyle('GT', fontSize=10)),
                         f"{grand_kg:,.1f}", f"{grand_lbs:,.1f}"])

        sum_table = Table(sum_data, colWidths=[3.2*inch, 1.0*inch, 1.0*inch])
        sum_table.setStyle(TableStyle([
            ('FONTSIZE', (0, 0), (-1, -1), 10),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('GRID', (0, 0), (-1, -2), 0.5, colors.HexColor('#D1D5DB')),
            ('ALIGN', (1, 0), (2, -1), 'RIGHT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('LINEABOVE', (0, -1), (-1, -1), 1.5, accent_color),
            ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#f1f5f9')),
        ]))
        elements.append(sum_table)


# ═══════════════════════════════════════════════════════════
# BUYER CREDIT NOTE (owner only) - reuses the owner BPL layout
# ═══════════════════════════════════════════════════════════


def generate_credit_owner_pdf(credit_data: Dict[str, Any]) -> bytes:
    """
    Owner credit note: the detailed BPL with credit columns added.
    Everything is in KG - credit $/kg, final vendor $/kg, credit $.
    """
    import io

    buffer = io.BytesIO()
    doc = BaseDocTemplate(buffer, pagesize=letter,
                         rightMargin=0.5*inch, leftMargin=0.5*inch,
                         topMargin=0.5*inch, bottomMargin=0.9*inch)
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id='normal')
    doc.addPageTemplates([PageTemplate(id='main', frames=frame, onPage=add_page_footer)])

    elements = []
    styles = getSampleStyleSheet()
    brand = colors.HexColor('#0A3D5C')
    credit_red = '#BE123C'

    _build_bpl_owner_header(elements, credit_data, brand, 'Credit Note', extra_rows=[
        ['Company:', credit_data.get('company_name', 'N/A'), 'Estimate #:', credit_data.get('estimate_number', 'N/A')],
        ['Vendor:', credit_data.get('vendor_name', 'N/A'), 'Submitted by:', credit_data.get('submitted_by') or 'N/A'],
    ])

    cell = ParagraphStyle('CreditCell', fontSize=8, leading=11)
    cell_r = ParagraphStyle('CreditCellR', parent=cell, alignment=TA_RIGHT)

    def money(v: float) -> str:
        return f"{v:,.2f}"

    def credit_cols(credits):
        """Stacked lines for the credit columns, one line per fish ('-' if not credited)."""
        per_kg, final, amount, reason = [], [], [], []
        for c in credits:
            if c:
                per_kg.append(money(c['credit_per_kg']))
                final.append(money(c['final_price_per_kg']))
                amount.append(f"<font color='{credit_red}'>-{money(c['credit_amount'])}</font>")
                reason.append(esc(c['reason']))
            else:
                # &nbsp; keeps an empty line so reasons stay aligned with their fish
                per_kg.append('-'); final.append('-'); amount.append('-'); reason.append('&nbsp;')
        return [Paragraph('<br/>'.join(per_kg), cell_r), Paragraph('<br/>'.join(final), cell_r),
                Paragraph('<br/>'.join(amount), cell_r), Paragraph('<br/>'.join(reason), cell)]

    summary = []  # (label, weight_kg, vendor $/kg, invoice, credit)

    for item in credit_data.get('items', []):
        label = f"{esc(item['fish_name'])} · {esc(item['cut_name'])} · {esc(item['grade_name'])}"
        if item.get('fish_size'):
            label += f" · {esc(item['fish_size'])}"

        # Sub-header bar (same as BPL) with the vendor's price per KG
        bar = Table([[
            Paragraph(f"<b>{label}</b>", ParagraphStyle('CreditSub', fontSize=10, textColor=colors.white)),
            Paragraph(f"Vendor <b>${money(item['vendor_price_per_kg'])}/KG</b>",
                      ParagraphStyle('CreditSubR', fontSize=10, textColor=colors.white, alignment=TA_RIGHT)),
        ]], colWidths=[5.0*inch, 2.5*inch])
        bar.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), brand),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        elements.append(bar)
        elements.append(Spacer(1, 0.08*inch))

        table_data = [['Box #', '# Pcs', 'Individual Wt (KG)', 'Credit ($/KG)',
                       'Final ($/KG)', 'Credit ($)', 'Reason', 'Total Wt (KG)']]
        total_kg = 0.0
        boxes = item.get('boxes', [])

        if not boxes:
            # Uploaded BPL - one credit on the whole product
            wt = float(item['invoice_weight_kg'])
            total_kg = wt
            table_data.append(['-', '-', Paragraph('Whole product', cell), *credit_cols([item.get('credit')]),
                               f"{wt:,.1f}"])

        for box in boxes:
            pieces = box.get('pieces', [])
            if pieces:
                weights = Paragraph('<br/>'.join(
                    f"Pc{p['piece_number']}: {float(p['weight_kg']):.1f}" for p in pieces), cell)
                credits = [p.get('credit') for p in pieces]
                box_kg = sum(float(p['weight_kg']) for p in pieces)
            else:
                from_kg, to_kg = box.get('weight_range_from_kg'), box.get('weight_range_to_kg')
                weights = Paragraph(
                    f"Range {float(from_kg):.3f}-{float(to_kg):.3f}" if from_kg is not None and to_kg is not None
                    else 'Whole box', cell)
                credits = [box.get('credit')]
                box_kg = float(box.get('net_weight_kg', 0))
            total_kg += box_kg
            table_data.append([str(box['box_number']), str(box.get('num_pieces', len(pieces))),
                               weights, *credit_cols(credits), f"{box_kg:.1f}"])

        table_data.append(['', '', '', '', '',
                           Paragraph(f"<font color='{credit_red}'><b>-{money(item['credit_amount'])}</b></font>", cell_r)
                           if item['credit_amount'] else '-',
                           '', f"{total_kg:,.1f}"])

        t = Table(table_data, colWidths=[0.45*inch, 0.45*inch, 1.3*inch, 0.95*inch,
                                         0.95*inch, 0.95*inch, 1.45*inch, 1.0*inch], repeatRows=1)
        t.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('GRID', (0, 0), (-1, -2), 0.5, colors.HexColor('#D1D5DB')),
            ('LINEABOVE', (0, -1), (-1, -1), 1, brand),
            ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
            ('ALIGN', (0, 0), (1, -1), 'CENTER'),
            ('ALIGN', (3, 0), (5, 0), 'RIGHT'),
            ('ALIGN', (7, 0), (7, -1), 'RIGHT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        elements.append(t)
        elements.append(Spacer(1, 0.15*inch))

        summary.append((label, float(item['invoice_weight_kg']), float(item['vendor_price_per_kg']),
                        float(item['vendor_invoice']), float(item['credit_amount'])))

    # ── Vendor invoice summary (KG) ──
    hdr = ParagraphStyle('SumCell', fontSize=9, leading=11)
    sum_data = [['', 'Wt (KG)', 'Vendor ($/KG)', 'Invoice ($)', 'Credit ($)', 'Net ($)']]
    for label, kg, price, invoice, credit in summary:
        sum_data.append([Paragraph(label, hdr), f"{kg:,.1f}", money(price), money(invoice),
                         f"-{money(credit)}" if credit else '-', money(invoice - credit)])
    sum_data.append([Paragraph('<b>Total</b>', hdr), f"{sum(r[1] for r in summary):,.1f}", '',
                     money(credit_data['vendor_invoice']), f"-{money(credit_data['credit_amount'])}",
                     money(credit_data['net_vendor_invoice'])])
    sum_table = Table(sum_data, colWidths=[2.7*inch, 0.8*inch, 1.0*inch, 1.0*inch, 1.0*inch, 1.0*inch])
    sum_table.setStyle(TableStyle([
        ('FONTSIZE', (0, 0), (-1, -1), 9),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#f1f5f9')),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('GRID', (0, 0), (-1, -2), 0.5, colors.HexColor('#D1D5DB')),
        ('ALIGN', (1, 0), (-1, -1), 'RIGHT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TEXTCOLOR', (4, 1), (4, -1), colors.HexColor(credit_red)),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('LINEABOVE', (0, -1), (-1, -1), 1.5, brand),
        ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
        ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#f1f5f9')),
    ]))
    elements.append(Spacer(1, 0.1*inch))
    elements.append(sum_table)

    if credit_data.get('notes'):
        elements.append(Spacer(1, 0.15*inch))
        elements.append(Paragraph("<b>Notes:</b>", styles['Normal']))
        elements.append(Paragraph(esc(credit_data['notes']), styles['Normal']))

    doc.build(elements)
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes
