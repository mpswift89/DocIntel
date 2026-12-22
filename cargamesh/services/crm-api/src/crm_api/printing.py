"""PDFs the courier prints: the e-CF printed copy (Representación Impresa) and the 4×6 package label.

The printed copy is an 80 mm thermal ticket, the format courier customers in the DR know, with everything DGII requires
of an RI: issuer and buyer data, e-NCF and type, lines, totals, the QR (version 8) pointing at DGII's timbre service,
the security code and the signature date. Server-side generation
means the macOS app, email and any future portal print the same document.
"""

from __future__ import annotations

import io
import textwrap
from decimal import Decimal

import segno
from reportlab.graphics.barcode import code128
from reportlab.lib.pagesizes import inch
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .db import PackageRow
from .dgii.ecf_xml import ECF_TYPES
from .models import CompanyRow, FiscalDocumentRow, FiscalLineRow

STATUS_ES = {"draft": "BORRADOR — SIN VALOR FISCAL", "signed": "PENDIENTE DE ENVÍO A DGII", "sent": "EN PROCESO DGII",
             "rejected": "RECHAZADO POR DGII — SIN VALOR FISCAL", "voided": "ANULADO"}


def _rd(v: Decimal) -> str:
    return f"RD${v:,.2f}"


def _qr_image(url: str) -> ImageReader:
    try:
        qr = segno.make(url, version=8, error="l", boost_error=False)  # DGII: QR version 8
    except segno.DataOverflowError:
        qr = segno.make(url, error="l")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=4, border=2)
    buf.seek(0)
    return ImageReader(buf)


# The ticket: fixed-width text for an 80 mm thermal printer, the format customers in the DR know.
TICKET_WIDTH, TICKET_MARGIN = 80 * mm, 4.4 * mm
TICKET_FONT, TICKET_SIZE, TICKET_LEADING = "Courier", 8.0, 10.6
TICKET_COLS = 42  # characters that fit in one line: 42 × 4.8 pt
RULE = "---"
ZERO = Decimal("0.00")


def _plain(text: str) -> str:
    """Capitals that the built-in font can draw (accents and Ñ are fine, dashes and dots from other sets are not)."""
    text = text.upper().replace("—", "-").replace("–", "-").replace("·", "-")
    return text.encode("latin-1", "replace").decode("latin-1")


def _row(label: str, value: str) -> list[str]:
    """Label on the left, value on the right; the value goes to its own line when both do not fit."""
    label, value = _plain(label), _plain(value)
    if len(label) + len(value) + 1 <= TICKET_COLS:
        return [label + value.rjust(TICKET_COLS - len(label))]
    return [label, *(v.rjust(TICKET_COLS) for v in textwrap.wrap(value, TICKET_COLS))]


def _wrapped(text: str) -> list[str]:
    return textwrap.wrap(_plain(text), TICKET_COLS)


def _charge(ln: FiscalLineRow) -> list[str]:
    """Description, ITBIS of the line and its value. "E" marks an exempt line, "N" one that is not billable."""
    name = ln.description.rsplit(" · ", 1)[0] if ln.package_id else ln.description  # the package is printed above
    mark = {4: "E", 3: "E", 0: "N"}.get(ln.billing_indicator, "")
    numbers = f"{ln.itbis_dop:>9,.2f}{ln.amount_dop:>10,.2f} {mark:1s}"
    *before, last = textwrap.wrap(_plain(name), TICKET_COLS - len(numbers) - 1) or [""]
    out = [*before, last.ljust(TICKET_COLS - len(numbers)) + numbers]
    if ln.quantity != 1:
        out.append(f"  {ln.quantity:g} X {ln.unit_price_dop:,.2f}")
    return out


def ticket_lines(doc: FiscalDocumentRow, lines: list[FiscalLineRow], company: CompanyRow, customer_casillero: str = "",
                 packages: dict[str, PackageRow] | None = None) -> list[str]:
    """The text of the printed invoice, above the DGII block."""
    packages = packages or {}
    out = [*_wrapped(company.legal_name or company.trade_name), *_wrapped(company.address), f"RNC {company.rnc}", RULE]
    if customer_casillero:
        out.append(_plain(customer_casillero))
    out += _wrapped(doc.buyer_name or "CONSUMIDOR FINAL")
    if doc.buyer_doc:
        label = {"rnc": "RNC", "cedula": "CEDULA", "passport": "PASAPORTE"}.get(doc.buyer_doc_type, "DOCUMENTO")
        out.append(f"{label} {doc.buyer_doc}")
    out += [RULE, *_wrapped(ECF_TYPES.get(doc.ecf_type, "Comprobante Fiscal Electrónico"))]
    out += _row("NOTA DE CREDITO" if doc.ecf_type == 34 else "FACTURA VENTA", doc.number)
    credit = doc.payment_type == 2
    out += _row("TERMINO", "CREDITO" if credit else "CONTRAENTREGA")
    if credit and doc.due_date:
        out += _row("VENCE", f"{doc.due_date:%Y.%m.%d}")
    out += _row("FECHA", f"{doc.issue_date:%Y.%m.%d}")
    if doc.encf:
        out += _row("E-NCF", doc.encf)
    if doc.seq_expires_on:
        out += _row("VALIDA HASTA", f"{doc.seq_expires_on:%Y-%m-%d}")
    if doc.ecf_type == 34:
        out += _row("MODIFICA", doc.ref_encf + (f" {doc.ref_date:%Y.%m.%d}" if doc.ref_date else ""))
    if doc.created_by:
        out += _row("CAJERO(A)", doc.created_by[:60])
    if doc.status not in ("accepted", "accepted_conditional"):
        out += [RULE, *(t.center(TICKET_COLS).rstrip() for t in _wrapped(STATUS_ES.get(doc.status, doc.status)))]
    out += [RULE, "DESCRIPCION".ljust(TICKET_COLS - 21) + "    ITBIS" + "     VALOR", RULE]

    current: str | None = None
    for ln in lines:
        if ln.package_id and ln.package_id != current:
            package = packages.get(ln.package_id)
            code = ln.description.rsplit(" · ", 1)[-1]
            out += ["", f"{_plain(code)}" + (f" - LBS {package.billable_lb or package.weight_lb:.2f}" if package else "")]
            if package and package.description:
                out.append(_plain(package.description)[:TICKET_COLS])
        elif not ln.package_id and current:
            out.append("")
        current = ln.package_id
        out += _charge(ln)

    out += [RULE, *_row("SUB-TOTAL", _rd(doc.total_dop - doc.itbis_dop)),
            *_row("DESCUENTO", _rd(ZERO)),  # customers look for it; discounts are credit notes here
            *_row("ITBIS", _rd(doc.itbis_dop)), *_row("TOTAL", _rd(doc.total_dop)), RULE,
            *_row("GRAVADO 18%", _rd(doc.taxed_dop)), *_row("EXENTO (E)", _rd(doc.exempt_dop))]
    if doc.non_billable_dop:
        out += _row("NO FACTURABLE (N)", _rd(doc.non_billable_dop))
    out += _row("EQUIVALE A", f"US${doc.total_usd:,.2f} A {doc.fx_usd_dop:,.2f}")
    return [*out, RULE, "GRACIAS POR PREFERIRNOS!"]


def invoice_pdf(doc: FiscalDocumentRow, lines: list[FiscalLineRow], company: CompanyRow,
                customer_casillero: str = "", packages: dict[str, PackageRow] | None = None) -> bytes:
    body = ticket_lines(doc, lines, company, customer_casillero, packages)
    footer = textwrap.wrap(company.invoice_footer, TICKET_COLS)
    qr_side = 34 * mm
    height = 12 * mm + TICKET_LEADING * len(body)
    height += qr_side + 4 * TICKET_LEADING if doc.qr_url else 0
    height += 5 * TICKET_LEADING + 9 * len(footer) + 6 * mm  # signature line, footer, margin

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(TICKET_WIDTH, height))
    left, right, middle = TICKET_MARGIN, TICKET_WIDTH - TICKET_MARGIN, TICKET_WIDTH / 2
    y = height - 9 * mm
    c.setFont(TICKET_FONT, TICKET_SIZE)
    c.setLineWidth(0.5)
    for text in body:
        if text == RULE:
            c.setDash(3, 1.5)
            c.line(left, y + 2.5, right, y + 2.5)
            c.setDash()
        elif text:
            c.drawString(left, y, text)
        y -= TICKET_LEADING

    # DGII block: QR + security code + signature date
    if doc.qr_url:
        y -= qr_side - TICKET_LEADING / 2
        c.drawImage(_qr_image(doc.qr_url), middle - qr_side / 2, y, width=qr_side, height=qr_side)
        for text in (f"Código de seguridad: {doc.security_code}",
                     f"Fecha de firma: {doc.signed_at:%d-%m-%Y %H:%M:%S}" if doc.signed_at else ""):
            y -= TICKET_LEADING
            c.drawCentredString(middle, y, text)

    y -= 3 * TICKET_LEADING
    c.line(middle - 25 * mm, y + 9, middle + 25 * mm, y + 9)
    c.drawCentredString(middle, y, _plain(customer_casillero) or "FIRMA")
    y -= 1.6 * TICKET_LEADING
    c.setFont(TICKET_FONT, 7)
    for text in footer:
        c.drawCentredString(middle, y, text)
        y -= 9
    c.showPage()
    c.save()
    return buf.getvalue()


def label_pdf(*, tenant_name: str, hawb: str, tracking: str, casillero: str, customer: str, branch: str,
              weight_lb: float, pieces: int, description: str, received: str) -> bytes:
    """4×6 in thermal label for the Miami warehouse (Code128 of the courier guía)."""
    buf = io.BytesIO()
    size = (4 * inch, 6 * inch)
    c = canvas.Canvas(buf, pagesize=size)
    w, h = size
    m = 0.2 * inch
    c.setFont("Helvetica-Bold", 13)
    c.drawString(m, h - m - 10, tenant_name[:34])
    c.setFont("Helvetica-Bold", 34)
    c.drawString(m, h - m - 56, casillero or "SIN CASILLERO")
    c.setFont("Helvetica", 11)
    c.drawString(m, h - m - 76, customer[:38])
    c.drawString(m, h - m - 92, f"Destino: {branch}"[:40])
    bar = code128.Code128(hawb, barHeight=0.9 * inch, barWidth=1.15)
    bar.drawOn(c, (w - bar.width) / 2, h / 2 - 0.2 * inch)
    c.setFont("Helvetica-Bold", 14)
    c.drawCentredString(w / 2, h / 2 - 0.42 * inch, hawb)
    c.setFont("Helvetica", 9)
    y = 1.35 * inch
    for text in (f"Tracking: {tracking}"[:48], f"Peso: {weight_lb:.1f} lb · Piezas: {pieces}",
                 f"Contenido: {description}"[:52], f"Recibido MIA: {received}"):
        c.drawString(m, y, text)
        y -= 13
    c.showPage()
    c.save()
    return buf.getvalue()
