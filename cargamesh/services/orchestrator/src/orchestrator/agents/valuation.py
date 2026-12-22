from __future__ import annotations

from cargamesh_common.domain import BillingQuote, DutyQuote, ReviewReason

from ..engine.graph import AgentResult, NodeContext
from ..engine.state import RunState


class ValuationAgent:
    name = "valuation"
    label = "Valuation & duties"
    description = "Applies the customs value (or the reviewer's override) and computes arancel / ISC / ITBIS."

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        appr = state.approval
        if appr and appr.decision == "approve" and appr.customs_value_override_usd is not None:
            new = round(appr.customs_value_override_usd, 2)
            old = state.customs_value_usd or 0.0
            factor = new / old if old else 0.0
            for i in state.items:
                i.value_usd = round(i.value_usd * factor, 2) if old else round(new / max(len(state.items), 1), 2)
            state.customs_value_usd, state.value_source = new, "reviewer_override"
            state.add_review(ReviewReason.VALUE_OVERRIDE, f"reviewer {appr.approver} set customs value ${old:,.2f} → ${new:,.2f}")
        s = state.scan
        pre = await ctx.tool("tariff_kb", "quote_billing", {
            "tenant_id": state.tenant_id, "weight_lb": s.weight_lb, "length_in": s.length_in, "width_in": s.width_in,
            "height_in": s.height_in, "customs_value_usd": state.customs_value_usd or 0.0, "duties_usd": 0.0})
        if not pre.get("ok"):
            raise RuntimeError(pre.get("error"))
        freight = pre["quote"]["freight_usd"]
        duties = await ctx.tool("tariff_kb", "quote_duties", {
            "items": [{"description": i.description, "value_usd": i.value_usd, "category": i.category, "qty": i.qty,
                       "confidence": i.confidence} for i in state.items],
            "freight_usd": freight})
        state.duties = DutyQuote.model_validate(duties)
        d = state.duties
        msg = (f"${d.customs_value_usd:,.2f} ≤ de minimis — exempt" if d.de_minimis_applied else
               f"Duties ${d.total_duties_usd:,.2f} (arancel {d.arancel_usd:,.2f}, ISC {d.isc_usd:,.2f}, ITBIS {d.itbis_usd:,.2f})")
        return AgentResult("billing_quote", msg, output={"customs_value_usd": d.customs_value_usd, "freight_usd": freight,
                                                          "de_minimis": d.de_minimis_applied, "duties_usd": d.total_duties_usd,
                                                          "value_source": state.value_source})


class BillingQuoteAgent:
    name = "billing_quote"
    label = "Billing quote"
    description = "Rate-card billing: billable vs volumetric weight, fuel, handling, insurance, ITBIS, DOP conversion."

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        s = state.scan
        res = await ctx.tool("tariff_kb", "quote_billing", {
            "tenant_id": state.tenant_id, "weight_lb": s.weight_lb, "length_in": s.length_in, "width_in": s.width_in,
            "height_in": s.height_in, "customs_value_usd": state.customs_value_usd or 0.0,
            "duties_usd": state.duties.total_duties_usd if state.duties else 0.0})
        if not res.get("ok"):
            raise RuntimeError(res.get("error"))
        state.billing = BillingQuote.model_validate(res["quote"])
        b = state.billing
        if b.total_usd > ctx.rules.billing_approval_threshold_usd:
            state.add_review(ReviewReason.HIGH_VALUE_BILL, f"bill ${b.total_usd:,.2f} > ${ctx.rules.billing_approval_threshold_usd:,.0f}")
        vol = f" (volumetric {b.volumetric_lb} lb)" if b.volumetric_lb > b.actual_lb else ""
        return AgentResult("review_gate", f"{b.billable_lb:g} lb billable{vol} → US${b.total_usd:,.2f} / RD${b.total_dop:,.2f}",
                           output=b.model_dump())
