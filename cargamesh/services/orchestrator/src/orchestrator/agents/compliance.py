from __future__ import annotations

from cargamesh_common.domain import HoldReason, Restriction, ReviewReason

from ..engine.graph import AgentResult, NodeContext
from ..engine.state import Hold, RunState


class ComplianceAgent:
    name = "compliance"
    label = "Compliance checks"
    description = "Prohibited/restricted goods, commercial quantities, split shipments (fraccionamiento), low-confidence classes."

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        rules = ctx.rules
        prohibited = [i for i in state.items if i.restriction == Restriction.PROHIBITED]
        if prohibited:
            state.hold = Hold(reason=HoldReason.PROHIBITED_ITEM,
                              note="; ".join(f"{i.description} ({i.category}): {i.restriction_note}" for i in prohibited))
            return AgentResult("hold", f"PROHIBITED: {', '.join(i.description for i in prohibited)}", "hold",
                               output={"prohibited": [i.category for i in prohibited]})
        checks: dict[str, str] = {}
        for i in state.items:
            if i.restriction == Restriction.RESTRICTED:
                state.add_review(ReviewReason.RESTRICTED_ITEM, f"{i.description}: {i.restriction_note}")
            if i.qty >= rules.commercial_qty_threshold:
                state.add_review(ReviewReason.COMMERCIAL_QUANTITY, f"{i.qty} units of '{i.description}' (≥{rules.commercial_qty_threshold})")
            if i.confidence < rules.low_confidence_threshold:
                state.add_review(ReviewReason.LOW_CLASSIFICATION_CONFIDENCE,
                                 f"'{i.description}' classified as {i.category} with confidence {i.confidence:.2f}")
        customs = state.customs_value_usd or 0.0
        if customs > rules.commercial_value_threshold_usd:
            state.add_review(ReviewReason.COMMERCIAL_QUANTITY, f"customs value ${customs:,.2f} > ${rules.commercial_value_threshold_usd:,.0f}")
        checks["restricted"] = str(any(i.restriction == Restriction.RESTRICTED for i in state.items))

        if state.client and customs <= rules.de_minimis_usd:
            merchant = (state.prealert or {}).get("merchant") or state.scan.merchant or None
            rel = await ctx.tool("crm_read", "find_related_shipments", {
                "tenant_id": state.tenant_id, "client_id": state.client["id"], "window_hours": rules.split_window_hours,
                "merchant": merchant, "exclude_tracking": state.scan.tracking})
            combined = round(rel["total_value_usd"] + customs, 2)
            checks["related_shipments"] = f"{rel['count']} (${rel['total_value_usd']:,.2f})"
            if rel["count"] and combined > rules.de_minimis_usd:
                state.add_review(ReviewReason.SPLIT_SHIPMENT,
                                 f"{rel['count']} other package(s) from {merchant or 'same client'} in {rules.split_window_hours}h; "
                                 f"combined ${combined:,.2f} > de minimis ${rules.de_minimis_usd:,.0f}")
        summary = "Flags: " + ", ".join(state.review_reasons) if state.review_reasons else "No compliance flags"
        return AgentResult("valuation", summary, output={"review_reasons": state.review_reasons, "checks": checks})
