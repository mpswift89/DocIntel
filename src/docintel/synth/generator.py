"""Synthetic messy invoices with ground truth.

Every document is rendered as a real digital PDF first (PyMuPDF, Base-14 fonts). A
"scanned" variant is that PDF rasterized, degraded (degrade.py) and re-embedded as
an image-only PDF, so its ground truth is exact by construction.

Three layouts keep the extractor honest:
  classic    US invoice, $ amounts, MM/DD/YYYY dates, sales tax, vendor top-left
  modern_eu  EU invoice, "1.234,50 EUR"-style amounts, "15 Mar 2026" dates, VAT, vendor in a
             "From" column below the title
  receipt_dr Dominican receipt, RD$ amounts, ISO dates, ITBIS 18 %, no customer
plus a memo (not an invoice) and defect injections that MUST go to review:
  math_error_total, math_error_line, missing_number.

All company and person names are invented.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import numpy as np
import pymupdf

from docintel.synth.degrade import add_image_page, degrade

CENT = Decimal("0.01")


def q2(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------------
# Content pools (fictional)
# ---------------------------------------------------------------------------------

VENDORS = {
    "classic": [
        ("Bluefin Office Supply Co.", ["1180 Harbor Blvd, Suite 4", "Tampa, FL 33602"]),
        ("Harbor & Pine Hardware", ["77 Mill Street", "Portland, ME 04101"]),
        ("Lumen Print Works LLC", ["2045 Clement Ave", "Alameda, CA 94501"]),
        ("Copperline Electrical Inc.", ["310 Foundry Road", "Columbus, OH 43215"]),
        ("Granite Peak Logistics", ["88 Ridgeview Pkwy", "Boulder, CO 80301"]),
    ],
    "modern_eu": [
        ("Nordlicht Design GmbH", ["Lindenstrasse 14", "10969 Berlin"]),
        ("Atelier Vermeil SARL", ["12 rue des Tanneurs", "69002 Lyon"]),
        ("Casa Olivar Estudio S.L.", ["Calle del Pez 21", "28004 Madrid"]),
    ],
    "receipt_dr": [
        ("Cafe Malecon", ["Av. George Washington 302", "Santo Domingo"]),
        ("Colmado La Esquina", ["C/ Duarte 45, Gazcue", "Santo Domingo"]),
        ("Panaderia Cordillera", ["Calle del Sol 118", "Santiago de los Caballeros"]),
    ],
}
CUSTOMERS = [
    ("Riverside Dental Group", ["455 Elm Court", "Springfield, IL 62704"]),
    ("Oakmont Property Management", ["9 Commerce Plaza", "Austin, TX 78701"]),
    ("Sunset Yoga Studio", ["1402 Ocean Ave", "Santa Monica, CA 90401"]),
    ("Kestrel Robotics Inc.", ["600 Innovation Way", "Pittsburgh, PA 15213"]),
    ("Delgado & Asociados", ["Av. Abraham Lincoln 1003", "Santo Domingo"]),
]
ITEMS = {
    "classic": [
        ("Copy paper, letter, 10 reams", 38, 62),
        ("Toner cartridge TN-450", 54, 89),
        ("Ergonomic office chair", 189, 329),
        ("USB-C docking station", 119, 229),
        ("Whiteboard markers (12 pk)", 9, 16),
        ("LED desk lamp", 24, 48),
        ("Shipping boxes, medium (25)", 21, 37),
        ("Label printer tape", 12, 22),
        ("Network cable Cat6 25ft", 8, 15),
        ("Heavy duty stapler", 17, 31),
        ("Surge protector 8-outlet", 19, 34),
        ("Wireless keyboard and mouse", 39, 69),
    ],
    "modern_eu": [
        ("UX research workshop", 85, 120),
        ("Brand identity design", 90, 140),
        ("Frontend development", 75, 110),
        ("Project management", 60, 95),
        ("Copywriting", 55, 80),
        ("QA testing", 50, 75),
    ],
    "receipt_dr": [
        ("Cafe con leche", 85, 140),
        ("Pan de agua", 10, 20),
        ("Empanada de pollo", 60, 95),
        ("Jugo de chinola", 90, 150),
        ("Agua 500ml", 25, 45),
        ("Mangu con salami", 220, 320),
        ("Habichuelas con dulce", 120, 180),
    ],
}


# ---------------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------------


@dataclass
class Item:
    description: str
    quantity: Decimal
    unit_price: Decimal
    amount: Decimal  # as printed


@dataclass
class Invoice:
    template: str
    vendor: str
    vendor_lines: list[str]
    customer: str | None
    customer_lines: list[str]
    number: str | None
    issued: date
    due: date | None
    currency: str
    items: list[Item]
    subtotal: Decimal
    discount: Decimal | None
    shipping: Decimal | None
    tax_rate: Decimal
    tax: Decimal
    total: Decimal
    defects: list[str] = field(default_factory=list)

    # -- formatting ------------------------------------------------------------------
    def num(self, v: Decimal) -> str:
        s = f"{abs(v):,.2f}"
        if self.template == "modern_eu":
            s = s.replace(",", "X").replace(".", ",").replace("X", ".")
        return ("-" if v < 0 else "") + s

    def money(self, v: Decimal) -> str:
        if self.template == "modern_eu":
            return f"{self.num(v)} EUR"
        if self.template == "receipt_dr":
            return f"RD$ {self.num(v)}"
        return f"${self.num(v)}"

    def qty(self, v: Decimal) -> str:
        s = format(v.normalize(), "f")
        return s.replace(".", ",") if self.template == "modern_eu" else s

    def rate(self) -> str:
        s = format(self.tax_rate.normalize(), "f")
        return (s.replace(".", ",") if self.template == "modern_eu" else s) + "%"

    def fdate(self, d: date) -> str:
        if self.template == "modern_eu":
            return d.strftime("%d %b %Y")
        if self.template == "receipt_dr":
            return d.isoformat()
        return d.strftime("%m/%d/%Y")

    def ground_truth(self) -> dict:
        def m(v: Decimal | None) -> str | None:
            return None if v is None else str(q2(v))

        return {
            "document_type": "receipt" if self.template == "receipt_dr" else "invoice",
            "fields": {
                "vendor_name": self.vendor,
                "customer_name": self.customer,
                "invoice_number": self.number,
                "invoice_date": self.issued.isoformat(),
                "due_date": self.due.isoformat() if self.due else None,
                "currency": self.currency,
                "subtotal": m(self.subtotal),
                "discount": m(self.discount),
                "shipping": m(self.shipping),
                "tax_rate": format(self.tax_rate.normalize(), "f"),
                "tax_amount": m(self.tax),
                "total": m(self.total),
            },
            "line_items": [
                {
                    "description": it.description,
                    "quantity": format(it.quantity.normalize(), "f"),
                    "unit_price": str(q2(it.unit_price)),
                    "amount": str(q2(it.amount)),
                }
                for it in self.items
            ],
        }


def make_invoice(
    rng: random.Random,
    template: str,
    *,
    n_items: int | None = None,
    discount: bool = False,
    shipping: bool = False,
    defects: tuple[str, ...] = (),
) -> Invoice:
    vendor, vendor_lines = rng.choice(VENDORS[template])
    customer, customer_lines = rng.choice(CUSTOMERS)
    issued = date(2026, rng.randint(1, 11), rng.randint(1, 28))
    n = n_items or rng.randint(2, 6)
    catalogue = ITEMS[template]
    items: list[Item] = []
    for desc, lo, hi in rng.sample(catalogue, k=min(n, len(catalogue))) + [
        rng.choice(catalogue) for _ in range(max(0, n - len(catalogue)))
    ]:
        if template == "modern_eu":
            qty = Decimal(rng.choice(["2", "3.5", "4", "6", "7.5", "8", "12"]))
            unit = Decimal(rng.randint(lo, hi))
        else:
            qty = Decimal(rng.randint(1, 4 if template == "receipt_dr" else 12))
            unit = q2(Decimal(rng.randint(lo * 100, hi * 100)) / 100)
            if template == "receipt_dr":
                unit = Decimal(rng.randint(lo, hi))  # whole pesos
        items.append(Item(desc, qty, unit, q2(qty * unit)))

    if "math_error_line" in defects:
        k = rng.randrange(len(items))
        items[k].amount = items[k].amount + Decimal("5.00")

    subtotal = q2(sum((it.amount for it in items), Decimal(0)))
    disc = q2(subtotal * Decimal("0.10")) if discount else None
    ship = Decimal(rng.choice(["12.50", "18.00", "24.95"])) if shipping else None
    rate = {
        "classic": Decimal(rng.choice(["6", "7", "8.25", "8.875"])),
        "modern_eu": Decimal("21"),
        "receipt_dr": Decimal("18"),
    }[template]
    base = subtotal - (disc or 0)
    tax = q2(base * rate / 100)
    total = base + (ship or 0) + tax
    if "math_error_total" in defects:
        total = total + Decimal("10.00")

    number = {
        "classic": f"INV-2026-{rng.randint(100, 9999):04d}",
        "modern_eu": f"2026-{rng.randint(100, 999)}",
        "receipt_dr": f"R-{rng.randint(10000, 99999)}",
    }[template]
    return Invoice(
        template=template,
        vendor=vendor,
        vendor_lines=vendor_lines,
        customer=None if template == "receipt_dr" else customer,
        customer_lines=[] if template == "receipt_dr" else customer_lines,
        number=None if "missing_number" in defects else number,
        issued=issued,
        due=None if template == "receipt_dr" else issued + timedelta(days=30),
        currency={"classic": "USD", "modern_eu": "EUR", "receipt_dr": "DOP"}[template],
        items=items,
        subtotal=subtotal,
        discount=disc,
        shipping=ship,
        tax_rate=rate,
        tax=tax,
        total=total,
        defects=list(defects),
    )


# ---------------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------------

GREY = (0.45, 0.45, 0.45)
LIGHT = (0.85, 0.85, 0.85)


def _text(page: pymupdf.Page, x: float, y: float, s: str, font: str = "helv", size: float = 10, color=(0, 0, 0)):
    page.insert_text((x, y), s, fontname=font, fontsize=size, color=color)


def _rtext(page: pymupdf.Page, right: float, y: float, s: str, font: str = "helv", size: float = 10, color=(0, 0, 0)):
    _text(page, right - pymupdf.get_text_length(s, fontname=font, fontsize=size), y, s, font, size, color)


def _ctext(page: pymupdf.Page, cx: float, y: float, s: str, font: str = "helv", size: float = 10):
    _text(page, cx - pymupdf.get_text_length(s, fontname=font, fontsize=size) / 2, y, s, font, size)


def render_classic(doc: pymupdf.Document, inv: Invoice) -> None:
    W, H, M = 612, 792, 50
    page = doc.new_page(width=W, height=H)

    def header(p: pymupdf.Page, cont: bool) -> float:
        _text(p, M, 70, inv.vendor, "hebo", 16)
        y = 88
        for line in inv.vendor_lines:
            _text(p, M, y, line, size=9, color=GREY)
            y += 12
        _rtext(p, W - M, 70, "INVOICE (continued)" if cont else "INVOICE", "hebo", 20)
        meta = [("Invoice #:", inv.number), ("Invoice Date:", inv.fdate(inv.issued))]
        if inv.due:
            meta.append(("Due Date:", inv.fdate(inv.due)))
        y = 100
        for label, value in meta:
            if value is None:
                continue
            _rtext(p, W - M - 110, y, label, "hebo", 9)
            _rtext(p, W - M, y, value, size=9)
            y += 14
        return 150

    def table_header(p: pymupdf.Page, y: float) -> float:
        p.draw_rect(pymupdf.Rect(M, y - 13, W - M, y + 5), color=None, fill=LIGHT)
        _text(p, M + 6, y, "Description", "hebo", 9)
        _rtext(p, 370, y, "Qty", "hebo", 9)
        _rtext(p, 465, y, "Unit Price", "hebo", 9)
        _rtext(p, W - M - 6, y, "Amount", "hebo", 9)
        return y + 20

    y = header(page, False)
    _text(page, M, y + 20, "BILL TO", "hebo", 9, GREY)
    _text(page, M, y + 34, inv.customer or "", "hebo", 10)
    yy = y + 47
    for line in inv.customer_lines:
        _text(page, M, yy, line, size=9)
        yy += 12
    y = table_header(page, 260)
    for it in inv.items:
        if y > H - 90:
            page = doc.new_page(width=W, height=H)
            header(page, True)
            y = table_header(page, 170)
        _text(page, M + 6, y, it.description, size=9)
        _rtext(page, 370, y, inv.qty(it.quantity), size=9)
        _rtext(page, 465, y, inv.money(it.unit_price), size=9)
        _rtext(page, W - M - 6, y, inv.money(it.amount), size=9)
        page.draw_line((M, y + 6), (W - M, y + 6), color=LIGHT, width=0.5)
        y += 19
    rows = [("Subtotal", inv.money(inv.subtotal))]
    if inv.discount is not None:
        rows.append(("Discount (10%)", "-" + inv.money(inv.discount)))
    if inv.shipping is not None:
        rows.append(("Shipping", inv.money(inv.shipping)))
    rows.append((f"Sales Tax ({inv.rate()})", inv.money(inv.tax)))
    rows.append(("Total Due", inv.money(inv.total)))
    if y + 20 * len(rows) + 60 > H:
        page = doc.new_page(width=W, height=H)
        header(page, True)
        y = 170
    y += 14
    for label, value in rows:
        bold = label == "Total Due"
        _rtext(page, 465, y, label, "hebo" if bold else "helv", 10 if bold else 9)
        _rtext(page, W - M - 6, y, value, "hebo" if bold else "helv", 10 if bold else 9)
        y += 17
    _text(page, M, H - 60, "Payment terms: Net 30. All amounts in USD.", size=8, color=GREY)
    _text(page, M, H - 48, "Thank you for your business!", size=8, color=GREY)


def render_modern_eu(doc: pymupdf.Document, inv: Invoice) -> None:
    W, H, M = 595, 842, 48  # A4
    page = doc.new_page(width=W, height=H)
    _text(page, M, 80, "Invoice", "hebo", 26)
    if inv.number:
        _text(page, M, 102, f"No. {inv.number}", size=11, color=GREY)
    _text(page, 330, 70, "From", "hebo", 8, GREY)
    _text(page, 330, 84, inv.vendor, "hebo", 11)
    y = 98
    for line in inv.vendor_lines:
        _text(page, 330, y, line, size=9)
        y += 12
    _text(page, M, 150, "Billed to", "hebo", 8, GREY)
    _text(page, M, 164, inv.customer or "", "hebo", 11)
    y = 178
    for line in inv.customer_lines:
        _text(page, M, y, line, size=9)
        y += 12
    _text(page, 330, 150, f"Issued {inv.fdate(inv.issued)}", size=10)
    if inv.due:
        _text(page, 330, 165, f"Due {inv.fdate(inv.due)}", size=10)
    y = 250
    _text(page, M, y, "Service", "hebo", 9)
    _rtext(page, 360, y, "Hours", "hebo", 9)
    _rtext(page, 450, y, "Rate", "hebo", 9)
    _rtext(page, W - M, y, "Total", "hebo", 9)
    page.draw_line((M, y + 7), (W - M, y + 7), color=(0, 0, 0), width=0.8)
    y += 24
    for it in inv.items:
        _text(page, M, y, it.description, size=10)
        _rtext(page, 360, y, inv.qty(it.quantity), size=10)
        _rtext(page, 450, y, inv.money(it.unit_price), size=10)
        _rtext(page, W - M, y, inv.money(it.amount), size=10)
        y += 20
    page.draw_line((300, y - 6), (W - M, y - 6), color=LIGHT, width=0.8)
    y += 10
    rows = [("Subtotal", inv.money(inv.subtotal))]
    if inv.discount is not None:
        rows.append(("Discount", "-" + inv.money(inv.discount)))
    if inv.shipping is not None:
        rows.append(("Shipping", inv.money(inv.shipping)))
    rows.append((f"VAT {inv.rate()}", inv.money(inv.tax)))
    for label, value in rows:
        _text(page, 330, y, label, size=10)
        _rtext(page, W - M, y, value, size=10)
        y += 18
    _text(page, 330, y + 6, "Amount due", "hebo", 12)
    _rtext(page, W - M, y + 6, inv.money(inv.total), "hebo", 12)
    _text(page, M, H - 60, "IBAN XX00 1234 5678 9012 3456 78  -  VAT ID XX999999999", size=8, color=GREY)
    _text(page, M, H - 48, "Payment within 30 days of the issue date.", size=8, color=GREY)


def render_receipt_dr(doc: pymupdf.Document, inv: Invoice) -> None:
    W = 260
    H = 330 + 16 * len(inv.items)
    page = doc.new_page(width=W, height=H)
    cx, L, R = W / 2, 18, W - 18
    _ctext(page, cx, 36, inv.vendor, "hebo", 13)
    y = 52
    for line in inv.vendor_lines:
        _ctext(page, cx, y, line, size=8)
        y += 11
    _ctext(page, cx, y, "RNC 1-01-00000-0  Tel. 809-555-0142", size=8)
    y += 22
    if inv.number:
        _text(page, L, y, f"Receipt #: {inv.number}", size=9)
        y += 13
    _text(page, L, y, f"Fecha: {inv.fdate(inv.issued)} 14:32", size=9)
    y += 10
    page.draw_line((L, y), (R, y), color=(0, 0, 0), width=0.6, dashes="[2 2] 0")
    y += 16
    for it in inv.items:
        _text(page, L, y, it.description, size=9)
        _rtext(page, 175, y, f"{inv.qty(it.quantity)} x {inv.num(it.unit_price)}", size=9)
        _rtext(page, R, y, inv.num(it.amount), size=9)
        y += 16
    page.draw_line((L, y - 6), (R, y - 6), color=(0, 0, 0), width=0.6, dashes="[2 2] 0")
    y += 10
    rows = [("SUBTOTAL", inv.money(inv.subtotal))]
    if inv.discount is not None:
        rows.append(("DESCUENTO", "-" + inv.money(inv.discount)))
    rows.append((f"ITBIS {inv.rate()}", inv.money(inv.tax)))
    for label, value in rows:
        _text(page, L, y, label, size=9)
        _rtext(page, R, y, value, size=9)
        y += 14
    _text(page, L, y + 4, "TOTAL", "hebo", 12)
    _rtext(page, R, y + 4, inv.money(inv.total), "hebo", 12)
    _ctext(page, cx, y + 36, "Gracias por su compra!", size=9)


def render_memo(doc: pymupdf.Document, rng: random.Random) -> dict:
    page = doc.new_page(width=612, height=792)
    _text(page, 60, 80, "MEMORANDUM", "hebo", 20)
    meta = [
        ("To:", "All staff"),
        ("From:", "Facilities Department"),
        ("Date:", "March 15, 2026"),
        ("Subject:", "Parking lot resurfacing"),
    ]
    y = 120
    for label, value in meta:
        _text(page, 60, y, label, "hebo", 10)
        _text(page, 130, y, value, size=10)
        y += 16
    body = [
        "The north parking lot will be resurfaced between March 23 and March 27.",
        "Please use the overflow lot on Fifth Street during this period. The project",
        f"has an approved budget of ${rng.randint(9, 14)},500.00 and is scheduled to finish on time.",
        "Contact the facilities desk at extension 4410 with any questions.",
    ]
    y += 20
    for line in body:
        _text(page, 60, y, line, size=10)
        y += 15
    return {"document_type": "other", "fields": {}, "line_items": []}


RENDERERS = {"classic": render_classic, "modern_eu": render_modern_eu, "receipt_dr": render_receipt_dr}


# ---------------------------------------------------------------------------------
# Cases and dataset
# ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class CaseSpec:
    case_id: str
    template: str  # classic | modern_eu | receipt_dr | memo
    seed: int
    scan: dict | None = None  # degradation recipe; None = digital PDF
    defects: tuple[str, ...] = ()
    n_items: int | None = None
    discount: bool = False
    shipping: bool = False
    must_review: bool = False
    note: str = ""


S = {"dpi": 300}
DEFAULT_CASES: tuple[CaseSpec, ...] = (
    # Digital PDFs
    CaseSpec("digital_classic_a", "classic", 101),
    CaseSpec("digital_classic_disc_ship", "classic", 102, discount=True, shipping=True),
    CaseSpec("digital_modern_eu", "modern_eu", 103),
    CaseSpec("digital_modern_eu_b", "modern_eu", 104),
    CaseSpec("digital_receipt_dr", "receipt_dr", 105),
    CaseSpec("digital_receipt_dr_b", "receipt_dr", 106),
    # Scans
    CaseSpec("scan_classic_clean", "classic", 201, {**S, "noise": 3}),
    CaseSpec("scan_classic_rot90", "classic", 202, {**S, "rotate": 90, "noise": 3}),
    CaseSpec("scan_classic_rot180", "classic", 203, {**S, "rotate": 180, "noise": 3}),
    CaseSpec("scan_modern_rot270", "modern_eu", 204, {**S, "rotate": 270, "noise": 3}),
    CaseSpec("scan_classic_skew4", "classic", 205, {**S, "skew": 4.0, "noise": 4}),
    CaseSpec("scan_modern_skew_neg3", "modern_eu", 206, {**S, "skew": -3.0, "noise": 4}),
    CaseSpec("scan_receipt_skew_neg6", "receipt_dr", 207, {**S, "skew": -6.0, "noise": 4}),
    CaseSpec("scan_classic_blur", "classic", 208, {**S, "blur": 1.3, "noise": 3}),
    CaseSpec("scan_classic_low_contrast", "classic", 209, {**S, "low_contrast": True, "noise": 5}),
    CaseSpec("scan_classic_shadow", "classic", 210, {**S, "shadow": 0.55, "noise": 4}),
    CaseSpec("scan_receipt_shadow", "receipt_dr", 211, {**S, "shadow": 0.5, "noise": 6}),
    CaseSpec("scan_classic_speckle", "classic", 212, {**S, "speckle": 0.004, "noise": 4}),
    CaseSpec("scan_modern_noise", "modern_eu", 213, {**S, "noise": 18}),
    CaseSpec("scan_classic_jpeg", "classic", 214, {**S, "jpeg": 30, "noise": 3}),
    CaseSpec("scan_classic_lowres", "classic", 215, {"dpi": 150, "noise": 3, "jpeg": 60}),
    CaseSpec(
        "scan_classic_combo",
        "classic",
        216,
        {**S, "skew": -2.5, "shadow": 0.4, "noise": 8, "speckle": 0.002, "jpeg": 45, "blur": 0.8},
        discount=True,
    ),
    CaseSpec("scan_classic_heavy_blur", "classic", 217, {**S, "blur": 3.6, "noise": 3}, note="near-illegible"),
    # Must-review defects
    CaseSpec("defect_math_total", "classic", 301, defects=("math_error_total",), must_review=True),
    CaseSpec(
        "defect_math_line_scan", "modern_eu", 302, {**S, "noise": 4}, defects=("math_error_line",), must_review=True
    ),
    CaseSpec("defect_missing_number", "classic", 303, defects=("missing_number",), must_review=True),
    CaseSpec("defect_not_invoice", "memo", 304, must_review=True),
    # Multi-page
    CaseSpec("multipage_classic", "classic", 401, n_items=30, shipping=True),
    CaseSpec("multipage_classic_scan", "classic", 402, {**S, "skew": 1.5, "noise": 5}, n_items=30),
)


def render_case(spec: CaseSpec) -> tuple[bytes, dict]:
    """Return (pdf_bytes, ground_truth) for one case."""
    rng = random.Random(spec.seed)
    digital = pymupdf.open()
    if spec.template == "memo":
        truth = render_memo(digital, rng)
    else:
        inv = make_invoice(
            rng,
            spec.template,
            n_items=spec.n_items,
            discount=spec.discount,
            shipping=spec.shipping,
            defects=spec.defects,
        )
        RENDERERS[spec.template](digital, inv)
        truth = inv.ground_truth()
    if spec.scan is None:
        data = digital.tobytes(garbage=3, deflate=True)
        digital.close()
        return data, truth

    dpi = int(spec.scan.get("dpi", 300))
    nrng = np.random.default_rng(spec.seed)
    scanned = pymupdf.open()
    for page in digital:
        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
        gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
        add_image_page(scanned, degrade(gray, spec.scan, nrng), dpi, spec.scan.get("jpeg"))
    data = scanned.tobytes(garbage=3, deflate=True)
    digital.close()
    scanned.close()
    return data, truth


def generate_dataset(out_dir: str | Path, cases: tuple[CaseSpec, ...] = DEFAULT_CASES) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    manifest = {"version": 1, "documents": []}
    for spec in cases:
        data, truth = render_case(spec)
        (out / f"{spec.case_id}.pdf").write_bytes(data)
        entry = {
            "id": spec.case_id,
            "file": f"{spec.case_id}.pdf",
            "template": spec.template,
            "kind": "scanned" if spec.scan else "digital",
            "scan": spec.scan,
            "defects": list(spec.defects),
            "must_review": spec.must_review,
            "note": spec.note,
            "truth": truth,
        }
        manifest["documents"].append(entry)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    return manifest
