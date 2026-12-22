"""PDFs the courier prints: the e-CF printed copy (Representación Impresa) and the 4×6 package label.

The printed copy shows what DGII requires of an RI: issuer and buyer data, e-NCF and type, lines, totals, the QR
(version 8) pointing at DGII's timbre service, the security code and the signature date. Server-side generation
means the macOS app, email and any future portal print the same document.
"""

from __future__ import annotations

import io
from decimal import Decimal

import segno
from reportlab.graphics.barcode import code128
from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER, inch
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .dgii.ecf_xml import ECF_TYPES, fdate
from .models import CompanyRow, FiscalDocumentRow, FiscalLineRow

STATUS_ES = {"draft": "BORRADOR — SIN VALOR FISCAL", "signed": "PENDIENTE DE ENVÍO A DGII", "sent": "EN PROCESO DGII",
             "rejected": "RECHAZADO POR DGII — SIN VALOR FISCAL", "voided": "ANULADO"}


def _rd(v: Decimal) -> str:
    return f"RD$ {v:,.2f}"


def _qr_image(url: str) -> ImageReader:
    try:
        qr = segno.make(url, version=8, error="l", boost_error=False)  # DGII: QR version 8
    except segno.DataOverflowError:
        qr = segno.make(url, error="l")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=4, border=2)
    buf.seek(0)
    return ImageReader(buf)


def invoice_pdf(doc: FiscalDocumentRow, lines: list[FiscalLineRow], company: CompanyRow,
                customer_casillero: str = "") -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    w, h = LETTER
    left, right = 18 * mm, w - 18 * mm
    y = h - 20 * mm

    c.setFont("Helvetica-Bold", 14)
    c.drawString(left, y, company.trade_name or company.legal_name)
    c.setFont("Helvetica", 8.5)
    for text in (company.legal_name, f"RNC {company.rnc}", company.address,
                 " · ".join(x for x in (company.phone, company.email, company.website) if x)):
        y -= 11
        c.drawString(left, y, text)

    c.setFont("Helvetica-Bold", 11)
    c.drawRightString(right, h - 20 * mm, ECF_TYPES.get(doc.ecf_type, "Comprobante Fiscal Electrónico"))
    c.setFont("Helvetica", 9)
    meta = [f"e-NCF: {doc.encf or '—'}", f"Factura interna: {doc.number}", f"Fecha de emisión: {fdate(doc.issue_date)}"]
    if doc.seq_expires_on:
        meta.append(f"Válida hasta: {fdate(doc.seq_expires_on)}")
    if doc.ecf_type == 34:
        meta.append(f"Modifica: {doc.ref_encf} ({fdate(doc.ref_date)})" if doc.ref_date else f"Modifica: {doc.ref_encf}")
    if doc.payment_type == 2 and doc.due_date:
        meta.append(f"Crédito · vence {fdate(doc.due_date)}")
    for i, text in enumerate(meta):
        c.drawRightString(right, h - 20 * mm - 13 * (i + 1), text)

    y -= 24
    c.setStrokeColor(colors.lightgrey)
    c.line(left, y, right, y)
    y -= 14
    c.setFont("Helvetica-Bold", 9)
    c.drawString(left, y, "Cliente")
    c.setFont("Helvetica", 9)
    buyer = doc.buyer_name + (f" · casillero {customer_casillero}" if customer_casillero else "")
    c.drawString(left + 50, y, buyer[:95])
    if doc.buyer_doc:
        y -= 12
        label = {"rnc": "RNC", "cedula": "Cédula", "passport": "Pasaporte"}.get(doc.buyer_doc_type, "Documento")
        c.drawString(left + 50, y, f"{label}: {doc.buyer_doc}")

    if doc.status not in ("accepted", "accepted_conditional"):
        c.saveState()
        c.setFillColor(colors.Color(0.86, 0.24, 0.24, alpha=0.18))
        c.setFont("Helvetica-Bold", 28)
        c.translate(w / 2, h / 2)
        c.rotate(30)
        c.drawCentredString(0, 0, STATUS_ES.get(doc.status, doc.status.upper()))
        c.restoreState()

    y -= 22
    c.setFillColor(colors.Color(0.95, 0.95, 0.95))
    c.rect(left, y - 4, right - left, 16, stroke=0, fill=1)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 8.5)
    cols = [left + 4, left + 300, left + 350, right - 75, right - 4]
    c.drawString(cols[0], y, "Descripción")
    c.drawString(cols[1], y, "Cant.")
    c.drawString(cols[2], y, "ITBIS")
    c.drawRightString(cols[3], y, "Precio")
    c.drawRightString(cols[4], y, "Importe")
    c.setFont("Helvetica", 8.5)
    for ln in lines:
        y -= 14
        if y < 60 * mm:
            c.showPage()
            y = h - 25 * mm
            c.setFont("Helvetica", 8.5)
        c.drawString(cols[0], y, ln.description[:62])
        c.drawString(cols[1], y, f"{ln.quantity:g}")
        c.drawString(cols[2], y, {1: "18%", 3: "0%", 4: "E", 0: "N/F"}.get(ln.billing_indicator, ""))
        c.drawRightString(cols[3], y, f"{ln.unit_price_dop:,.2f}")
        c.drawRightString(cols[4], y, f"{ln.amount_dop:,.2f}")

    y -= 20
    c.line(left, y + 8, right, y + 8)
    totals = [("Subtotal gravado", doc.taxed_dop), ("Exento", doc.exempt_dop), ("ITBIS 18%", doc.itbis_dop)]
    if doc.non_billable_dop:
        totals.append(("No facturable", doc.non_billable_dop))
    totals.append(("TOTAL", doc.total_dop))
    for label, value in totals:
        c.setFont("Helvetica-Bold" if label == "TOTAL" else "Helvetica", 10 if label == "TOTAL" else 9)
        c.drawRightString(right - 95, y, label)
        c.drawRightString(right, y, _rd(value))
        y -= 13
    c.setFont("Helvetica", 8)
    c.drawRightString(right, y, f"Equivalente US$ {doc.total_usd:,.2f} · tasa {doc.fx_usd_dop:,.2f} DOP/USD")

    # DGII block: QR + security code + signature date
    if doc.qr_url:
        c.drawImage(_qr_image(doc.qr_url), left, 18 * mm, width=34 * mm, height=34 * mm)
        c.setFont("Helvetica", 8.5)
        c.drawString(left + 38 * mm, 18 * mm + 26 * mm, f"Código de seguridad: {doc.security_code}")
        if doc.signed_at:
            c.drawString(left + 38 * mm, 18 * mm + 20 * mm,
                         f"Fecha de firma digital: {doc.signed_at.strftime('%d-%m-%Y %H:%M:%S')}")
        c.drawString(left + 38 * mm, 18 * mm + 14 * mm, "Verifique este comprobante escaneando el código QR.")
    if company.invoice_footer:
        c.setFont("Helvetica-Oblique", 7.5)
        c.drawString(left, 12 * mm, company.invoice_footer[:150])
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
