"""Guard policy shared by the orchestrator (to decide when to interrupt for a human) and the
mcp-crm-write server (to independently refuse unapproved writes: defense in depth)."""

from __future__ import annotations

from typing import Any

from .domain import Restriction, ReviewReason, TariffRuleSet

GUARDED_ACTIONS = ("apply_valuation", "create_billing_invoice")


def deviates(a: float | None, b: float | None, rules: TariffRuleSet) -> bool:
    if a is None or b is None:
        return False
    diff = abs(a - b)
    base = max(abs(b), 0.01)
    return diff > rules.value_deviation_min_usd and diff / base > rules.value_deviation_pct


def category_restrictions(categories: list[str], rules: TariffRuleSet) -> tuple[list[str], list[str]]:
    restricted, prohibited = [], []
    for cat in categories:
        c = rules.category(cat)
        if c.restriction == Restriction.PROHIBITED:
            prohibited.append(cat)
        elif c.restriction == Restriction.RESTRICTED:
            restricted.append(cat)
    return restricted, prohibited


def guard_reasons(action: str, payload: dict[str, Any], rules: TariffRuleSet) -> tuple[list[str], list[str]]:
    """Return (blocking_errors, approval_reasons) for a guarded CRM write.

    blocking_errors: the write must be refused even with an approval.
    approval_reasons: the write needs a valid HITL approval token.
    """
    blocking: list[str] = []
    reasons: list[str] = list(dict.fromkeys(payload.get("review_reasons") or []))
    categories = list(payload.get("categories") or [])
    restricted, prohibited = category_restrictions(categories, rules)
    if prohibited:
        blocking.append(f"prohibited categories cannot be valued or billed: {', '.join(prohibited)}")
    if restricted and ReviewReason.RESTRICTED_ITEM not in reasons:
        reasons.append(ReviewReason.RESTRICTED_ITEM)

    if action == "apply_valuation":
        customs = payload.get("customs_value_usd")
        if customs is None or customs < 0:
            blocking.append("customs_value_usd is required and must be >= 0")
        invoice = payload.get("invoice_value_usd")
        if deviates(customs, invoice, rules) and ReviewReason.VALUE_OVERRIDE not in reasons:
            reasons.append(ReviewReason.VALUE_OVERRIDE)
        if invoice is None and (customs or 0) > rules.de_minimis_usd:
            blocking.append("values above de minimis require an invoice on file")
    elif action == "create_billing_invoice":
        total = float(payload.get("total_usd") or 0)
        if total <= 0:
            blocking.append("total_usd must be > 0")
        if total > rules.billing_approval_threshold_usd and ReviewReason.HIGH_VALUE_BILL not in reasons:
            reasons.append(ReviewReason.HIGH_VALUE_BILL)
    return blocking, [str(r) for r in reasons]
