"""The printed invoice: an 80 mm ticket that keeps its columns, adds up, and says everything DGII asks for."""

import re
from datetime import date, datetime
from decimal import Decimal as D

import pytest
from crm_api.db import PackageRow
from crm_api.models import CompanyRow, FiscalDocumentRow, FiscalLineRow
from crm_api.printing import RULE, TICKET_COLS, invoice_pdf, ticket_lines

COMPANY = CompanyRow(legal_name="Ruta Azul Courier SRL (demo)", trade_name="Ruta Azul", rnc="900000011",
                     address="Av. Winston Churchill 1100, Piantini", invoice_footer="Gracias. " * 20)
PACKAGE = PackageRow(id="p1", hawb="RA26000123", description="Artículo personal", weight_lb=2.2, billable_lb=3.4)


def line(kind: str, text: str, amount: str, itbis: str = "0.00", indicator: int = 4, **kw) -> FiscalLineRow:
    fields = {"package_id": "p1", "quantity": D(1), "unit_price_dop": D(amount), **kw}
    return FiscalLineRow(kind=kind, description=text, amount_dop=D(amount), itbis_dop=D(itbis),
                         billing_indicator=indicator, **fields)


LINES = [
    line("freight", "Flete aéreo Miami–RD · RA26000123", "271.50", "48.87", 1),
    line("duties", "Impuestos aduanales (DGA) pagados por cuenta del cliente · RA26000123", "30.25"),
    line("other", "Caja de cartón", "200.00", "36.00", 1, package_id=None, quantity=D(2), unit_price_dop=D(100)),
]


def invoice(**kw) -> FiscalDocumentRow:
    base = {"number": "RA-F-2026-000012", "ecf_type": 32, "encf": "E320000000012", "seq_expires_on": date(2027, 12, 31),
            "buyer_name": "María Peña (demo)", "buyer_doc": "99912345678", "buyer_doc_type": "cedula",
            "issue_date": date(2026, 11, 18), "payment_type": 1, "fx_usd_dop": D("60.00"), "taxed_dop": D("471.50"),
            "exempt_dop": D("30.25"), "non_billable_dop": D(0), "itbis_dop": D("84.87"), "total_dop": D("586.62"),
            "total_usd": D("9.78"), "status": "accepted", "security_code": "aB3dE9", "created_by": "Caja (demo)",
            "signed_at": datetime(2026, 11, 18, 10, 30), "qr_url": "https://example.com/consultatimbrefc?x=1"}
    return FiscalDocumentRow(**base | kw)


def ticket(**kw) -> list[str]:
    return ticket_lines(invoice(**kw), LINES, COMPANY, "RA-000007", {"p1": PACKAGE})


def test_every_line_fits_the_paper():
    long = ticket(buyer_name="Importadora de Repuestos y Accesorios del Cibao Central SRL (demo)",
                  number="RA-F-2026-000012-MUY-LARGO-PARA-LA-LINEA", created_by="Nombre " * 9)
    assert all(len(t) <= TICKET_COLS for t in long), [t for t in long if len(t) > TICKET_COLS]


def test_the_format_customers_know():
    text = "\n".join(ticket())
    for part in ("CEDULA 99912345678", "RA26000123 - LBS 3.40\nARTÍCULO PERSONAL\nFLETE AÉREO", "CONTRAENTREGA",
                 "2026.11.18", "2027-12-31", "E320000000012", "CAJERO(A)", "GRACIAS POR PREFERIRNOS!"):
        assert part in text, part
    assert "RA26000123" not in text.split("ARTÍCULO PERSONAL")[1]  # the guía is printed once, above its charges
    assert re.search(r"^FLETE AÉREO MIAMI-RD +48\.87 +271\.50 *$", text, re.M)
    assert re.search(r"^CUENTA DEL CLIENTE +0\.00 +30\.25 E$", text, re.M)
    assert "  2 X 100.00" in text


def test_the_amounts_on_paper_add_up():
    rows = ticket()
    body = rows[rows.index(next(r for r in rows if r.startswith("DESCRIPCION"))) + 2 :]
    items = [m for r in body[: body.index(RULE)] if (m := re.search(r"([\d,]+\.\d\d) +([\d,]+\.\d\d) [EN ]?$", r))]
    totals = {r.split("  ")[0]: D(r.split("RD$")[1].replace(",", "")) for r in rows if "RD$" in r}
    assert len(items) == 3
    assert sum(D(m[1]) for m in items) == totals["ITBIS"]
    assert sum(D(m[2]) for m in items) == totals["SUB-TOTAL"]
    assert totals["SUB-TOTAL"] + totals["ITBIS"] == totals["TOTAL"]


@pytest.mark.parametrize(("status", "words"), [("draft", "SIN VALOR FISCAL"), ("voided", "ANULADO"),
                                               ("signed", "PENDIENTE"), ("accepted", "")])
def test_a_ticket_without_fiscal_value_says_so(status, words):
    text = "\n".join(ticket(status=status))
    assert (words in text) if words else ("SIN VALOR" not in text and "ANULADO" not in text)


def test_pdf_grows_with_the_invoice():
    def height(pdf: bytes) -> float:
        return float(re.search(rb"/MediaBox \[ ?0 0 [\d.]+ ([\d.]+)", pdf)[1])

    short = invoice_pdf(invoice(), LINES[:1], COMPANY, "RA-000007", {"p1": PACKAGE})
    long = invoice_pdf(invoice(), LINES * 30, COMPANY, "RA-000007", {"p1": PACKAGE})
    assert short.startswith(b"%PDF") and height(long) > height(short) + 500
