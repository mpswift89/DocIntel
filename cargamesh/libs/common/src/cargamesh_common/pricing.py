"""Deterministic money math: billable weight, DR duties (arancel/ISC/ITBIS) and courier billing.

All arithmetic is done in Decimal and rounded half-up to cents; results are exposed as floats
so they serialise cleanly to JSON / MCP structured content.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal

from .domain import BillingQuote, ClassifiedItem, DutyLine, DutyQuote, RateCard, TariffRuleSet

CENT = Decimal("0.01")


def d(value: float | int | str | Decimal | None) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def money(value: Decimal | float | int) -> float:
    return float(d(value).quantize(CENT, rounding=ROUND_HALF_UP))


def billable_weight(
    weight_lb: float,
    length_in: float | None,
    width_in: float | None,
    height_in: float | None,
    *,
    divisor: float = 166.0,
    min_lb: float = 1.0,
) -> tuple[float, float, float]:
    """Return (actual_lb, volumetric_lb, billable_lb). Billable weight rounds up to whole pounds."""
    volumetric = 0.0
    if length_in and width_in and height_in:
        volumetric = round(length_in * width_in * height_in / divisor, 2)
    billable = max(weight_lb, volumetric, min_lb)
    return round(weight_lb, 2), volumetric, float(math.ceil(billable - 1e-9))


def quote_duties(items: Iterable[ClassifiedItem], rules: TariffRuleSet, freight_usd: float) -> DutyQuote:
    """DR courier import taxes (synthetic simplified model, see data/seed/tariff_rules.json).

    * customs value <= de minimis  -> exempt from arancel, ISC and ITBIS.
    * otherwise, per line: base = value + prorated freight; arancel = base*rate;
      ISC = (base+arancel)*isc; ITBIS = (base+arancel+ISC)*itbis unless the category is exempt.
    """
    items = list(items)
    customs_value = sum((d(i.value_usd) for i in items), Decimal("0"))
    freight = d(freight_usd)
    if customs_value <= d(rules.de_minimis_usd):
        return DutyQuote(
            customs_value_usd=money(customs_value),
            freight_usd=money(freight),
            de_minimis_applied=True,
            rules_version=rules.version,
        )

    lines: list[DutyLine] = []
    tot_ar = tot_isc = tot_itbis = Decimal("0")
    itbis_rate = d(rules.itbis_rate)
    for item in items:
        share = d(item.value_usd) / customs_value if customs_value else Decimal("0")
        base = d(item.value_usd) + freight * share
        arancel = base * d(item.arancel)
        isc = (base + arancel) * d(item.isc)
        itbis = Decimal("0") if item.itbis_exempt else (base + arancel + isc) * itbis_rate
        lines.append(
            DutyLine(
                description=item.description,
                category=item.category,
                taxable_base_usd=money(base),
                arancel_usd=money(arancel),
                isc_usd=money(isc),
                itbis_usd=money(itbis),
            )
        )
        tot_ar += arancel
        tot_isc += isc
        tot_itbis += itbis

    ar, isc, itbis = money(tot_ar), money(tot_isc), money(tot_itbis)
    return DutyQuote(
        customs_value_usd=money(customs_value),
        freight_usd=money(freight),
        de_minimis_applied=False,
        arancel_usd=ar,
        isc_usd=isc,
        itbis_usd=itbis,
        total_duties_usd=money(d(ar) + d(isc) + d(itbis)),
        lines=lines,
        rules_version=rules.version,
    )


def freight_for(rate_card: RateCard, billable_lb: float) -> float:
    return money(d(billable_lb) * d(rate_card.rate_per_lb))


def quote_billing(
    rate_card: RateCard,
    *,
    weight_lb: float,
    length_in: float | None,
    width_in: float | None,
    height_in: float | None,
    customs_value_usd: float,
    duties_usd: float,
) -> BillingQuote:
    actual, volumetric, billable = billable_weight(
        weight_lb,
        length_in,
        width_in,
        height_in,
        divisor=rate_card.volumetric_divisor,
        min_lb=rate_card.min_lb,
    )
    freight = d(freight_for(rate_card, billable))
    fuel = d(money(freight * d(rate_card.fuel_pct)))
    handling = d(money(rate_card.handling_fee_usd))
    insurance = Decimal("0")
    if rate_card.insurance_pct and customs_value_usd > rate_card.insurance_min_value_usd:
        insurance = d(money(d(customs_value_usd) * d(rate_card.insurance_pct)))
    services = freight + fuel + handling + insurance
    service_itbis = d(money(services * d(rate_card.service_itbis_pct)))
    duties = d(duties_usd)
    total = services + service_itbis + duties
    return BillingQuote(
        actual_lb=actual,
        volumetric_lb=volumetric,
        billable_lb=billable,
        freight_usd=money(freight),
        fuel_usd=money(fuel),
        handling_usd=money(handling),
        insurance_usd=money(insurance),
        service_itbis_usd=money(service_itbis),
        duties_usd=money(duties),
        total_usd=money(total),
        total_dop=money(total * d(rate_card.fx_dop_per_usd)),
        fx_dop_per_usd=rate_card.fx_dop_per_usd,
    )
