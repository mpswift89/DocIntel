"""Grounding, deterministic math, confidence and the routing decision (no model)."""

from decimal import Decimal

import pytest

from docintel.assessment import assess, feedback_for
from docintel.extract.grounding import Grounder
from docintel.extract.schema import LLMExtraction
from docintel.fields import FieldKind
from docintel.models import ExtractedField, GroundingStatus, LineItem
from docintel.routing.confidence import field_confidence, ocr_factor, should_escalate
from docintel.verify import verify_dates, verify_math

from .conftest import INVOICE_ROWS, answer_for_invoice_rows, doc_from_rows, field, make_settings


@pytest.fixture
def doc():
    return doc_from_rows(INVOICE_ROWS)


@pytest.fixture
def grounder(doc):
    return Grounder(doc, make_settings(), ".")


# -- grounding ------------------------------------------------------------------------


def test_exact_money_grounding_narrows_bbox(grounder, doc):
    r = grounder.ground(FieldKind.MONEY, "$130.44", ["p1-l12"])
    assert r.status is GroundingStatus.EXACT
    assert r.citation.line_ids == ["p1-l12"]
    line = doc.line_map()["p1-l12"]
    assert r.citation.bbox.x0 > line.bbox.x0  # the amount, not the "Total Due" label


def test_money_matches_regardless_of_formatting(grounder):
    assert grounder.ground(FieldKind.MONEY, "130.44", ["p1-l12"]).status is GroundingStatus.EXACT
    assert grounder.ground(FieldKind.MONEY, "USD 130.440", ["p1-l12"]).status is GroundingStatus.EXACT


def test_wrong_citation_is_relocated_to_nearest_occurrence(grounder):
    r = grounder.ground(FieldKind.MONEY, "$130.44", ["p1-l3"])
    assert r.status is GroundingStatus.RELOCATED
    assert r.citation.line_ids == ["p1-l12"]
    assert "p1-l12" in r.issues[0]


def test_value_absent_from_document_is_ungrounded(grounder):
    r = grounder.ground(FieldKind.MONEY, "$131.00", ["p1-l12"])
    assert r.status is GroundingStatus.UNGROUNDED and r.citation is None


def test_unknown_line_ids_are_reported(grounder):
    r = grounder.ground(FieldKind.TEXT, "INV-2026-0042", ["p9-l99"])
    assert r.status is GroundingStatus.RELOCATED
    assert any("unknown line id" in i for i in r.issues)


def test_text_fuzzy_tolerates_ocr_noise():
    doc = doc_from_rows(["Harbor & Pine Hardvvare  INVOICE"], conf=92)
    r = Grounder(doc, make_settings(), ".").ground(FieldKind.TEXT, "Harbor & Pine Hardware", ["p1-l1"])
    assert r.status is GroundingStatus.FUZZY
    assert r.matched_conf == 92


def test_date_grounding_accepts_other_spellings(grounder):
    assert grounder.ground(FieldKind.DATE, "2026-03-15", ["p1-l3"]).status is GroundingStatus.EXACT
    assert grounder.ground(FieldKind.DATE, "March 15, 2026", ["p1-l3"]).status is GroundingStatus.EXACT


def test_percent_and_currency(grounder):
    assert grounder.ground(FieldKind.PERCENT, "8.25", ["p1-l11"]).status is GroundingStatus.EXACT
    assert grounder.ground(FieldKind.CURRENCY, "$", ["p1-l12"]).status is GroundingStatus.EXACT


# -- math -----------------------------------------------------------------------------


def _fields(**values) -> dict[str, ExtractedField]:
    return {
        name: ExtractedField(name=name, kind=FieldKind.MONEY, found=True, raw_value=v, value=v,
                             grounding=GroundingStatus.EXACT, confidence=1.0)
        for name, v in values.items()
    }  # fmt: skip


def _items(*rows) -> list[LineItem]:
    return [
        LineItem(index=i, description=f"item {i}", quantity=q, unit_price=p, amount=a,
                 grounding=GroundingStatus.EXACT, confidence=1.0)
        for i, (q, p, a) in enumerate(rows, start=1)
    ]  # fmt: skip


TOL = Decimal("0.01")


def by_name(checks):
    return {c.name: c for c in checks}


def test_math_all_pass():
    checks = by_name(
        verify_math(
            _fields(subtotal="120.50", tax_rate="8.25", tax_amount="9.94", total="130.44"),
            _items(("2", "45.00", "90.00"), ("1", "30.50", "30.50")),
            TOL,
        )
    )
    assert {n: c.status for n, c in checks.items()} == {
        "line_item_1_extension": "pass",
        "line_item_2_extension": "pass",
        "items_sum_to_subtotal": "pass",
        "tax_matches_rate": "pass",
        "total_reconciles": "pass",
    }


def test_math_catches_wrong_extension_and_total():
    checks = by_name(
        verify_math(
            _fields(subtotal="120.50", tax_rate="8.25", tax_amount="9.94", total="140.44"),
            _items(("2", "45.00", "95.00"), ("1", "30.50", "25.50")),
            TOL,
        )
    )
    assert checks["line_item_1_extension"].status == "fail"
    assert checks["line_item_1_extension"].delta == "5.00"
    assert checks["total_reconciles"].status == "fail"
    assert checks["total_reconciles"].expected == "130.44"


def test_rounding_within_tolerance_passes():
    checks = by_name(verify_math(_fields(subtotal="99.99", tax_rate="7", tax_amount="7.00", total="106.99"), [], TOL))
    assert checks["tax_matches_rate"].status == "pass"  # 6.9993 -> 7.00


def test_tax_on_shipping_and_tax_inclusive_totals():
    shipped = by_name(verify_math(_fields(subtotal="100.00", shipping="10.00", tax_rate="10", tax_amount="11.00",
                                          total="121.00"), [], TOL))  # fmt: skip
    assert shipped["tax_matches_rate"].status == "pass" and "shipping" in shipped["tax_matches_rate"].message
    inclusive = by_name(verify_math(_fields(subtotal="118.00", tax_amount="18.00", total="118.00"), [], TOL))
    assert inclusive["total_reconciles"].status == "pass" and "inclusive" in inclusive["total_reconciles"].message


def test_receipt_without_subtotal_sums_items_to_total():
    checks = by_name(verify_math(_fields(total="50.00"), _items(("1", "20.00", "20.00"), ("3", "10.00", "30.00")), TOL))
    assert checks["items_sum_to_total"].status == "pass"


def test_discount_sign_does_not_matter_and_negative_total_fails():
    a = by_name(verify_math(_fields(subtotal="100.00", discount="-10.00", total="90.00"), [], TOL))
    b = by_name(verify_math(_fields(subtotal="100.00", discount="10.00", total="90.00"), [], TOL))
    assert a["total_reconciles"].status == b["total_reconciles"].status == "pass"
    neg = by_name(verify_math(_fields(total="-5.00"), [], TOL))
    assert neg["no_negative_amounts"].status == "fail"


def test_a_missing_amount_fails_the_sum_instead_of_skipping_it():
    items = _items(("1", "20.00", None), ("1", "10.00", "10.00"))
    checks = by_name(verify_math(_fields(subtotal="30.00"), items, TOL))
    assert checks["items_sum_to_subtotal"].status == "fail"
    assert "1 without an amount" in checks["items_sum_to_subtotal"].message


def test_line_taxes_must_add_up_to_the_tax():
    items = _items((None, None, "271.50"), (None, None, "30.25"), (None, None, "21.50"))
    for item, tax in zip(items, ("48.87", "0.00", "3.87"), strict=True):
        item.tax = tax
    good = by_name(verify_math(_fields(subtotal="323.25", tax_amount="52.74", total="375.99"), items, TOL))
    assert good["line_taxes_sum_to_tax"].status == "pass"
    bad = by_name(verify_math(_fields(subtotal="323.25", tax_amount="70.74", total="393.99"), items, TOL))
    assert bad["total_reconciles"].status == "pass"  # the totals agree with each other...
    assert bad["line_taxes_sum_to_tax"].status == "fail"  # ...but not with the lines


def test_due_before_issue_fails():
    f = {
        "invoice_date": ExtractedField(name="invoice_date", kind=FieldKind.DATE, found=True, value="2026-03-15"),
        "due_date": ExtractedField(name="due_date", kind=FieldKind.DATE, found=True, value="2026-03-01"),
    }
    assert verify_dates(f)[0].status == "fail"


# -- confidence -------------------------------------------------------------------------


def test_ocr_factor_and_field_confidence():
    assert ocr_factor(None) == 1.0
    assert ocr_factor(96) == 1.0
    assert ocr_factor(80) == pytest.approx(0.80)
    assert ocr_factor(10) == 0.3
    assert field_confidence(GroundingStatus.EXACT, "high", None, True) == 1.0
    assert field_confidence(GroundingStatus.UNGROUNDED, "high", None, True) == 0.0
    assert field_confidence(GroundingStatus.EXACT, "low", None, True) == pytest.approx(0.6)


# -- assessment end to end (model JSON -> decision) ------------------------------------------


def run(doc, answer, **settings):
    return assess(LLMExtraction.model_validate(answer), doc, make_settings(**settings))


def test_correct_answer_is_auto_approved(doc):
    a = run(doc, answer_for_invoice_rows())
    assert a.decision.status == "auto_approved", a.decision.reasons
    assert a.fields["total"].value == "130.44"
    assert a.fields["invoice_date"].value == "2026-03-15"
    assert a.fields["currency"].value == "USD"
    assert a.fields["tax_rate"].value == "8.25"
    assert a.decision.confidence >= 0.95
    assert all(c.status == "pass" for c in a.math_checks)


def test_computed_total_is_caught_even_though_math_passes(doc):
    """The model 'fixes' a total to one not printed anywhere: math can't catch it, grounding does."""
    rows = [*INVOICE_ROWS[:11], "Total Due  $131.44", *INVOICE_ROWS[12:]]
    doc = doc_from_rows(rows)
    a = run(doc, answer_for_invoice_rows(total=field(value="$130.44", line_ids=["p1-l12"])))
    assert a.fields["total"].grounding is GroundingStatus.UNGROUNDED
    assert a.decision.status == "needs_review"
    assert "ungrounded_value" in {r.code for r in a.decision.hard_reasons}
    assert should_escalate(a.decision)


def test_printed_math_error_routes_to_review(doc):
    rows = [*INVOICE_ROWS[:11], "Total Due  $140.44", *INVOICE_ROWS[12:]]
    a = run(doc_from_rows(rows), answer_for_invoice_rows(total=field(value="$140.44", line_ids=["p1-l12"])))
    assert a.decision.status == "needs_review"
    assert a.fields["total"].confidence <= 0.4
    assert "math_mismatch" in {r.code for r in a.decision.hard_reasons}
    assert any("do not add up" in line and "140.44" in line for line in feedback_for(a))


def test_missing_required_field(doc):
    a = run(doc, answer_for_invoice_rows(invoice_number=field(found=False)))
    assert a.decision.status == "needs_review"
    assert ("missing_required_field", "invoice_number") in {(r.code, r.field) for r in a.decision.reasons}


def test_relocated_citation_is_soft(doc):
    a = run(doc, answer_for_invoice_rows(invoice_number=field(value="INV-2026-0042", line_ids=["p1-l7"])))
    assert a.fields["invoice_number"].grounding is GroundingStatus.RELOCATED
    assert a.fields["invoice_number"].citation.line_ids == ["p1-l2"]
    assert "citation_corrected" in {r.code for r in a.decision.reasons}
    assert not any(r.code == "citation_corrected" for r in a.decision.hard_reasons)


def test_not_an_invoice(doc):
    answer = answer_for_invoice_rows()
    answer["document_type"] = "other"
    assert "unsupported_document_type" in {r.code for r in run(doc, answer).decision.hard_reasons}


def test_low_ocr_confidence_lowers_document_confidence():
    a = run(doc_from_rows(INVOICE_ROWS, conf=72), answer_for_invoice_rows())
    assert a.decision.status == "needs_review"
    assert a.decision.confidence < 0.85


def test_threshold_is_configurable(doc):
    answer = answer_for_invoice_rows(customer_name=field(value="Riverside Dental Group", line_ids=["p1-l6"],
                                                         confidence="medium"))  # fmt: skip
    assert run(doc, answer).decision.status == "auto_approved"  # 0.9 >= 0.85
    assert run(doc, answer, auto_approve_threshold=0.95).decision.status == "needs_review"


def test_lenient_parsing_of_sloppy_model_output(doc):
    answer = answer_for_invoice_rows()
    answer["fields"]["subtotal"] = {"found": "true", "line_ids": "p1-l10", "value": 120.5, "confidence": "HIGH"}
    del answer["fields"]["shipping"]
    answer["document_type"] = "Invoice "
    a = run(doc, answer)
    assert a.fields["subtotal"].value == "120.50"
    assert not a.fields["shipping"].found
    assert a.document_type == "invoice"
