"""Money math checked against hand calculations, plus the guard policy shared by the orchestrator and mcp-crm-write."""

from __future__ import annotations

import pytest
from cargamesh_common.domain import ClassifiedItem, Restriction
from cargamesh_common.policy import deviates, guard_reasons
from cargamesh_common.pricing import billable_weight, quote_billing, quote_duties
from cargamesh_common.rules import load_rate_cards, load_tariff_rules

RULES = load_tariff_rules()


def item(value: float, category: str, **kw) -> ClassifiedItem:
    cat = RULES.category(category)
    return ClassifiedItem(description=category, value_usd=value, category=category, hs_code=cat.hs_code,
                          arancel=cat.arancel, isc=cat.isc, itbis_exempt=cat.itbis_exempt, **kw)


def test_billable_weight_uses_volumetric_and_rounds_up():
    assert billable_weight(2.0, 24, 18, 16) == (2.0, 41.64, 42.0)  # 6912 / 166 = 41.64 -> 42
    assert billable_weight(3.01, None, None, None) == (3.01, 0.0, 4.0)
    assert billable_weight(0.2, 2, 2, 2) == (0.2, 0.05, 1.0)  # minimum 1 lb
    assert billable_weight(4.0, 14, 10, 8, divisor=139)[1] == 8.06


def test_de_minimis_boundary_is_inclusive():
    at = quote_duties([item(200.00, "apparel")], RULES, freight_usd=9.0)
    above = quote_duties([item(200.01, "apparel")], RULES, freight_usd=9.0)
    assert at.de_minimis_applied and at.total_duties_usd == 0
    assert not above.de_minimis_applied and above.total_duties_usd > 0


def test_electronics_duties_by_hand():
    # base = 450 + 90 freight = 540; arancel 8% = 43.20; ITBIS 18% of 583.20 = 104.976 -> 104.98
    q = quote_duties([item(450.0, "electronics")], RULES, freight_usd=90.0)
    assert (q.arancel_usd, q.isc_usd, q.itbis_usd, q.total_duties_usd) == (43.20, 0.0, 104.98, 148.18)


def test_perfume_isc_compounds_and_books_are_exempt():
    # base 260 + 9 = 269; arancel 20% = 53.80; ISC 10% of 322.80 = 32.28; ITBIS 18% of 355.08 = 63.9144
    q = quote_duties([item(260.0, "perfume")], RULES, freight_usd=9.0)
    assert (q.arancel_usd, q.isc_usd, q.itbis_usd) == (53.80, 32.28, 63.91)
    books = quote_duties([item(250.0, "books")], RULES, freight_usd=18.0)
    assert books.total_duties_usd == 0 and not books.de_minimis_applied


def test_freight_is_prorated_across_lines():
    q = quote_duties([item(300.0, "electronics"), item(100.0, "toys")], RULES, freight_usd=40.0)
    # electronics base 330 -> 26.40 arancel; toys base 110 -> 22.00 arancel
    assert q.arancel_usd == pytest.approx(48.40, abs=0.01)


def test_billing_quote_ruta_azul_by_hand():
    card = load_rate_cards()["ruta-azul"]
    b = quote_billing(card, weight_lb=6.0, length_in=18, width_in=12, height_in=4, customs_value_usd=699.0, duties_usd=125.82)
    # 6 lb * 2.25 = 13.50; fuel 8% = 1.08; handling 1.50; insurance 1.5% of 699 = 10.49 (rounded)
    assert (b.billable_lb, b.freight_usd, b.fuel_usd, b.handling_usd, b.insurance_usd) == (6.0, 13.50, 1.08, 1.50, 10.49)
    services = 13.50 + 1.08 + 1.50 + 10.49
    assert b.service_itbis_usd == round(services * 0.18, 2)
    assert b.total_usd == pytest.approx(services + b.service_itbis_usd + 125.82, abs=0.005)
    assert b.total_dop == pytest.approx(b.total_usd * b.fx_dop_per_usd, abs=0.01)


def test_deviation_needs_both_relative_and_absolute_gap():
    assert not deviates(100.0, 105.0, RULES)   # 5%
    assert not deviates(20.0, 25.0, RULES)     # 25% but only $5
    assert deviates(100.0, 120.0, RULES)
    assert not deviates(None, 120.0, RULES)


@pytest.mark.parametrize(("action", "payload", "blocking", "reasons"), [
    ("apply_valuation", {"customs_value_usd": 80, "invoice_value_usd": 80, "categories": ["apparel"]}, False, []),
    ("apply_valuation", {"customs_value_usd": 80, "invoice_value_usd": 80, "categories": ["firearms"]}, True, []),
    ("apply_valuation", {"customs_value_usd": 80, "invoice_value_usd": 80, "categories": ["supplements"]}, False, ["restricted_item"]),
    ("apply_valuation", {"customs_value_usd": 50, "invoice_value_usd": 120, "categories": []}, False, ["value_override"]),
    ("apply_valuation", {"customs_value_usd": 350, "invoice_value_usd": None, "categories": []}, True, []),
    ("apply_valuation", {"customs_value_usd": 150, "invoice_value_usd": None, "categories": []}, False, []),
    ("create_billing_invoice", {"total_usd": 0, "categories": []}, True, []),
    ("create_billing_invoice", {"total_usd": 500.01, "categories": []}, False, ["high_value_bill"]),
    ("create_billing_invoice", {"total_usd": 499.99, "categories": [], "review_reasons": ["split_shipment_suspected"]},
     False, ["split_shipment_suspected"]),
])
def test_guard_policy(action, payload, blocking, reasons):
    b, r = guard_reasons(action, payload, RULES)
    assert bool(b) is blocking
    assert r == reasons


def test_restriction_enum_round_trips():
    assert item(10, "supplements", restriction=Restriction.RESTRICTED).restriction == "restricted"
