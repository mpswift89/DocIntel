"""Deterministic math verification with exact Decimals (no floats, no LLM).

Checks (each one is skipped silently when its inputs are absent):
  line_item_<n>_extension   quantity x unit_price == amount   (rounded half-up to cents)
  items_sum_to_subtotal     sum(line amounts) == subtotal
  items_sum_to_total        sum(line amounts) == total   (no subtotal/tax/discount/shipping)
  tax_matches_rate          rate% x base == tax, for base in the common conventions
  total_reconciles          subtotal - discount + shipping + tax == total
                            (tax-inclusive receipts: subtotal - discount + shipping == total)
  no_negative_amounts       money fields other than discount are >= 0
  due_date_not_before_issue due_date >= invoice_date

A failed check means the numbers we READ disagree with each other. Either we
misread something (escalation can fix that) or the document itself is wrong (a
person must look). Both outcomes route to review; nothing is silently "corrected".
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from docintel.fields import MONEY_FIELDS
from docintel.models import ExtractedField, LineItem, MathCheck

CENT = Decimal("0.01")


def _d(value: str | None) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _f(fields: dict[str, ExtractedField], name: str) -> Decimal | None:
    f = fields.get(name)
    return _d(f.value) if f and f.found else None


def _check(name: str, expected: Decimal, actual: Decimal, tol: Decimal, fields: list[str], what: str) -> MathCheck:
    delta = actual - expected
    ok = abs(delta) <= tol
    return MathCheck(
        name=name,
        status="pass" if ok else "fail",
        expected=str(expected),
        actual=str(actual),
        delta=str(delta),
        fields=fields,
        message=f"{what}: expected {expected}, document says {actual}" + ("" if ok else f" (off by {delta})"),
    )


def verify_math(fields: dict[str, ExtractedField], items: list[LineItem], tol: Decimal) -> list[MathCheck]:
    checks: list[MathCheck] = []

    for it in items:
        q, p, a = _d(it.quantity), _d(it.unit_price), _d(it.amount)
        if q is not None and p is not None and a is not None:
            expected = (q * p).quantize(CENT, rounding=ROUND_HALF_UP)
            checks.append(
                _check(
                    f"line_item_{it.index}_extension",
                    expected,
                    a,
                    tol,
                    [f"line_items[{it.index}]"],
                    f"line {it.index} ({it.description[:40]}): {q} x {p}",
                )
            )

    subtotal = _f(fields, "subtotal")
    discount = abs(_f(fields, "discount") or Decimal(0))
    shipping = _f(fields, "shipping") or Decimal(0)
    tax = _f(fields, "tax_amount")
    rate = _f(fields, "tax_rate")
    total = _f(fields, "total")

    amounts = [_d(it.amount) for it in items]
    if items and all(a is not None for a in amounts):
        items_sum = sum(amounts, Decimal(0))  # type: ignore[arg-type]
        if subtotal is not None:
            checks.append(
                _check(
                    "items_sum_to_subtotal", items_sum, subtotal, tol, ["subtotal", "line_items"], "sum of line items"
                )
            )
        elif total is not None and tax is None and not discount and not shipping:
            checks.append(
                _check("items_sum_to_total", items_sum, total, tol, ["total", "line_items"], "sum of line items")
            )
    elif items and subtotal is not None:
        checks.append(
            MathCheck(
                name="items_sum_to_subtotal",
                status="skipped",
                message="some line items have no amount",
                fields=["subtotal", "line_items"],
            )
        )

    if rate is not None and tax is not None and subtotal is not None:
        bases = {
            "subtotal - discount": subtotal - discount,
            "subtotal": subtotal,
            "subtotal - discount + shipping": subtotal - discount + shipping,
        }
        passed = None
        for label, base in bases.items():
            expected = (base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
            if abs(expected - tax) <= tol:
                passed = _check("tax_matches_rate", expected, tax, tol, ["tax_amount", "tax_rate", "subtotal"],
                                f"{rate}% of {label}")  # fmt: skip
                break
        if passed is None:
            base = subtotal - discount
            expected = (base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
            passed = _check("tax_matches_rate", expected, tax, tol, ["tax_amount", "tax_rate", "subtotal"],
                            f"{rate}% of subtotal - discount")  # fmt: skip
        checks.append(passed)

    if total is not None and subtotal is not None:
        comps = ["total", "subtotal"] + [n for n, v in (("discount", discount), ("shipping", shipping)) if v]
        expected = subtotal - discount + shipping + (tax or Decimal(0))
        check = _check("total_reconciles", expected, total, tol, comps + (["tax_amount"] if tax is not None else []),
                       "subtotal - discount + shipping + tax")  # fmt: skip
        if check.status == "fail" and tax is not None:
            inclusive = subtotal - discount + shipping
            if abs(inclusive - total) <= tol:
                check = _check("total_reconciles", inclusive, total, tol, comps,
                               "tax-inclusive: subtotal - discount + shipping")  # fmt: skip
        checks.append(check)

    negatives = [n for n in MONEY_FIELDS if n != "discount" and (v := _f(fields, n)) is not None and v < 0]
    if negatives:
        checks.append(
            MathCheck(
                name="no_negative_amounts",
                status="fail",
                message=f"negative amount in: {', '.join(negatives)}",
                fields=negatives,
            )
        )
    return checks


def verify_dates(fields: dict[str, ExtractedField]) -> list[MathCheck]:
    issued, due = fields.get("invoice_date"), fields.get("due_date")
    if not (issued and due and issued.found and due.found and issued.value and due.value):
        return []
    try:
        a, b = date.fromisoformat(issued.value), date.fromisoformat(due.value)
    except ValueError:
        return []
    ok = b >= a
    return [
        MathCheck(
            name="due_date_not_before_issue",
            status="pass" if ok else "fail",
            expected=f">= {a.isoformat()}",
            actual=b.isoformat(),
            fields=["invoice_date", "due_date"],
            message="due date is on or after the issue date" if ok else "due date is before the issue date",
        )
    ]
