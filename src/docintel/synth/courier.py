"""Dominican courier invoices: the 80 mm thermal ticket a customer gets when they pick up a package.

The layout follows a real ticket line by line. Every value is invented, and the identity numbers cannot belong to
anybody: RNCs start with 9 and cédulas with 999, ranges that are not issued (their check digits are valid).

What makes this layout hard, and useful to test:
  * two numbers identify it: the internal invoice number (FTxxx-000000) and the NCF
  * "VALIDA HASTA" is the expiry date of the NCF, not a due date
  * the first column of amounts is the ITBIS of the line, the second its value; "E" marks an exempt line
  * the ITBIS total is not a percentage of the subtotal, because some lines are exempt
  * the freight ("FLETE AEREO") is a line of the invoice, not a shipping cost added to it
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import pymupdf

CENT = Decimal("0.01")
ITBIS = Decimal("0.18")
COLS = 48  # characters per line on an 80 mm printer
FONT, SIZE, LEADING = "ubuntm", 8.6, 11.2
MARGIN = 11.0

# (name on the ticket, sector, RNC, customer code prefix, branch code, tracking prefix)
COURIERS = (
    ("ANTILLA PAQ CARGO & COURIER SRL", "ENSANCHE LAS PALMAS", "900000038", "AP", "PAL", "ANMIA"),
    ("RUTA AZUL COURIER SRL", "PIANTINI", "900000011", "RA", "PIA", "RAMIA"),
    ("CARIBE EXPRESS BOX SRL", "BELLA VISTA", "900000046", "CE", "BVI", "CEMIA"),
    ("CIBAO CARGO & COURIER SRL", "LOS JARDINES", "900000054", "CC", "JAR", "CCMIA"),
    ("ISLA PAQ LOGISTICS SRL", "NACO", "900000062", "IP", "NAC", "IPMIA"),
    ("MANGO BOX COURIER SRL", "GAZCUE", "900000072", "MB", "GAZ", "MBMIA"),
    ("PALMERA AIR CARGO SRL", "ENSANCHE OZAMA", "900000089", "PA", "OZA", "PAMIA"),
    ("AMBAR EXPRESS COURIER SRL", "VILLA OLGA", "900000097", "AE", "VOL", "AEMIA"),
)
FIRST = (
    "ANA LUCIA", "JOSE ALBERTO", "CARMEN ROSA", "LUIS MANUEL", "YOKASTA", "RAFAEL ANTONIO", "MARIEL", "PEDRO JULIO",
    "ALTAGRACIA", "WILKIN", "ROSANNA", "FRANKLIN", "INDHIRA", "RAMON EMILIO", "SORIBEL", "JUAN CARLOS", "KATHERINE",
    "STARLIN", "MASSIEL", "HECTOR DAVID",
)  # fmt: skip
LAST = ("PEREZ", "RODRIGUEZ", "DE LA CRUZ", "MARTINEZ", "PEÑA", "SANTANA", "REYES", "ROSARIO", "GUZMAN", "JIMENEZ",
        "POLANCO", "TAVERAS", "BATISTA", "FELIZ", "NUÑEZ", "MEJIA", "ALMONTE", "CASTILLO")  # fmt: skip
COMPANIES = ("FERRETERIA EL TORNILLO SRL", "CLINICA DENTAL SONRISA SRL", "REPUESTOS DEL ESTE SRL", "MODA CARIBE EIRL",
             "TECNO SOLUCIONES GUAYACAN SRL", "COLMADO LA ESQUINA SRL")  # fmt: skip
CONTENTS = ("ARTICULO PERSONAL", "ROPA Y CALZADO", "ACCESORIOS CELULAR", "REPUESTO DE VEHICULO", "COSMETICOS",
            "JUGUETES", "ARTICULOS DEL HOGAR", "LIBROS", "EQUIPO ELECTRONICO", "SUPLEMENTOS")  # fmt: skip


def q2(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def check_digit_cedula(ten: str) -> str:
    total = sum(sum(divmod(int(d) * (1 + i % 2), 10)) for i, d in enumerate(ten))
    return str(-total % 10)


def check_digit_rnc(eight: str) -> str:
    r = sum(int(d) * w for d, w in zip(eight, (7, 9, 8, 6, 5, 4, 3, 2), strict=True)) % 11
    return {0: "2", 1: "1"}.get(r, str(11 - r))


@dataclass
class Charge:
    description: str
    amount: Decimal
    itbis: Decimal
    exempt: bool


@dataclass
class Package:
    tracking: str
    pounds: Decimal
    content: str
    charges: list[Charge]


@dataclass
class CourierInvoice:
    vendor: str
    sector: str
    rnc: str
    code: str
    customer: str
    document: str  # "CEDULA 999..." or "RNC 9..."
    number: str | None
    term: str
    issued: date
    ncf: str
    ncf_until: date
    cashier: str
    packages: list[Package]
    subtotal: Decimal
    discount: Decimal
    itbis: Decimal
    total: Decimal
    defects: list[str] = field(default_factory=list)

    @property
    def charges(self) -> list[Charge]:
        return [c for p in self.packages for c in p.charges]

    def ground_truth(self) -> dict:
        return {
            "document_type": "invoice",
            "fields": {
                "vendor_name": self.vendor,
                "customer_name": self.customer,
                "invoice_number": self.number,
                "invoice_date": self.issued.isoformat(),
                "due_date": None,
                "currency": "DOP",
                "subtotal": str(self.subtotal),
                "discount": str(self.discount),
                "shipping": None,
                "tax_rate": None,
                "tax_amount": str(self.itbis),
                "total": str(self.total),
            },
            "line_items": [
                {"description": c.description, "quantity": None, "unit_price": None, "amount": str(c.amount)}
                for c in self.charges
            ],
            # Printed and known, but not extracted by the default field list.
            "extra": {
                "ncf": self.ncf,
                "vendor_rnc": self.rnc,
                "customer_code": self.code,
                "customer_id": self.document,
            },
        }


def make_courier_invoice(
    rng: random.Random, *, packages: int | None = None, discount: bool = False, defects: tuple[str, ...] = ()
) -> CourierInvoice:
    vendor, sector, rnc, prefix, branch, tracking = rng.choice(COURIERS)
    company = rng.random() < 0.2
    if company:
        base = f"900{rng.randint(10000, 99999)}"
        customer, document = rng.choice(COMPANIES), f"RNC {base}{check_digit_rnc(base)}"
    else:
        base = f"999{rng.randint(0, 9_999_999):07d}"
        customer = f"{rng.choice(FIRST)} {rng.choice(LAST)} {rng.choice(LAST)}"
        document = f"CEDULA {base}{check_digit_cedula(base)}"

    # Prices per pound, in pesos: each courier charges a little differently.
    freight, airport, fuel, dga, fee = (
        Decimal(rng.randint(lo, hi)) / 100
        for lo, hi in ((9200, 12800), (900, 1300), (5200, 7600), (700, 950), (680, 880))
    )
    service = rng.choice(("PRIORITY", "PRIORITY", "EXPRESO", "ECONOMICO"))
    pkgs = []
    for _ in range(packages or rng.choice((1, 1, 1, 1, 2, 2, 3))):
        pounds = Decimal(rng.choice((rng.randint(5, 60), rng.randint(10, 250)))) / 10
        charges = [
            (f"FLETE AEREO {service}", freight, False),
            ("AIRPORT FEE", airport, True),
            ("COMBUSTIBLE", fuel, True),
            ("SERVICIOS DGA", dga, True),
            ("TASA DGA", fee, False),
        ]
        rows = []
        for description, rate, exempt in charges:
            amount = q2(rate * pounds)
            rows.append(Charge(description, amount, Decimal("0.00") if exempt else q2(amount * ITBIS), exempt))
        if rng.random() < 0.2:
            amount = Decimal(rng.randint(100, 350))
            rows.append(Charge("ENTREGA A DOMICILIO", q2(amount), q2(amount * ITBIS), False))
        pkgs.append(Package(f"{tracking}{rng.randint(1_000_000, 1_999_999):09d}", pounds, rng.choice(CONTENTS), rows))

    all_charges = [c for p in pkgs for c in p.charges]
    itbis = sum((c.itbis for c in all_charges), Decimal("0.00"))
    if "math_error_line" in defects:
        broken = rng.choice(all_charges)
        subtotal = sum((c.amount for c in all_charges), Decimal("0.00"))
        broken.amount += Decimal("50.00")
    else:
        subtotal = sum((c.amount for c in all_charges), Decimal("0.00"))
    off = q2(subtotal * Decimal(rng.choice(("0.05", "0.10")))) if discount else Decimal("0.00")
    total = subtotal - off + itbis
    if "math_error_total" in defects:
        total += Decimal("100.00")
    if "math_error_itbis" in defects:
        itbis += Decimal("18.00")

    issued = date(2026, rng.randint(1, 12), rng.randint(1, 21))
    return CourierInvoice(
        vendor=vendor,
        sector=sector,
        rnc=rnc,
        code=f"{prefix}-{rng.randint(1, 19999):06d}",
        customer=customer,
        document=document,
        number=None if "missing_number" in defects else f"FT{branch}-{rng.randint(1000, 99999):06d}",
        term="CREDITO 15 DIAS" if company else "CONTRAENTREGA",
        issued=issued,
        ncf=f"E{31 if company else 32}{rng.randint(1000, 999_999):010d}",
        ncf_until=date(2027, 12, 31),
        cashier=f"{rng.choice(FIRST).split()[0]} {rng.choice(LAST)}",
        packages=pkgs,
        subtotal=subtotal,
        discount=off,
        itbis=itbis,
        total=total,
        defects=list(defects),
    )


def ticket_lines(inv: CourierInvoice) -> list[str]:
    """The ticket as fixed-width text. "---" is a dashed rule, "___" the signature line."""

    def row(left: str, right: str = "") -> str:
        return left + right.rjust(COLS - len(left)) if right else left

    def money(v: Decimal) -> str:
        return f"RD${v:,.2f}"

    out = [inv.vendor, inv.sector, f"RNC {inv.rnc}", "---", inv.code, inv.customer, inv.document, "---"]
    if inv.number:
        out.append(row("FACTURA VENTA", inv.number))
    out += [
        row("TERMINO", inv.term),
        row("FECHA", inv.issued.strftime("%Y.%m.%d")),
        row("NCF", inv.ncf),
        row("VALIDA HASTA", inv.ncf_until.isoformat()),
        "DOCUMENTO NO FISCAL",
        row("CAJERO(A)", inv.cashier),
        "---",
        f"{'DESCRIPCION':<30}{'ITBIS':>6}{'VALOR':>10}",
        "---",
    ]
    for p in inv.packages:
        out += ["", f"{p.tracking} - LBS {p.pounds:.2f}", p.content]
        for c in p.charges:
            out.append(f"{c.description:<27}{c.itbis:>9,.2f}{c.amount:>10,.2f}" + (" E" if c.exempt else ""))
    out += [
        "---",
        row("SUB-TOTAL", money(inv.subtotal)),
        row("DESCUENTO", money(inv.discount)),
        row("ITBIS", money(inv.itbis)),
        row("TOTAL", money(inv.total)),
        "---",
        "---",
        "GRACIAS POR PREFERIRNOS!",
        "",
        "",
        "",
        "___",
        inv.code.center(COLS).rstrip(),
    ]
    return out


def render_courier(doc: pymupdf.Document, inv: CourierInvoice) -> None:
    lines = ticket_lines(inv)
    font = pymupdf.Font(FONT)
    width = 2 * MARGIN + COLS * SIZE * 0.5
    page = doc.new_page(width=width, height=40 + LEADING * len(lines) + 24)
    page.insert_font(fontname=FONT, fontbuffer=font.buffer)
    y = 34.0
    for line in lines:
        if line == "---":
            page.draw_line((MARGIN, y - 3), (width - MARGIN, y - 3), width=0.5, dashes="[3 1.2] 0")
        elif line == "___":
            page.draw_line((width * 0.2, y - 3), (width * 0.82, y - 3), width=0.7)
        elif line:
            page.insert_text((MARGIN, y), line, fontname=FONT, fontsize=SIZE)
        y += LEADING
