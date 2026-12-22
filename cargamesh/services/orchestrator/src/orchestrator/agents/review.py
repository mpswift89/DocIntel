from __future__ import annotations

import uuid
from typing import Any

from cargamesh_common.domain import HoldReason
from cargamesh_common.hitl import mint_token
from cargamesh_common.llm import LLMRequest

from ..engine.graph import AgentResult, NodeContext
from ..engine.state import Hold, RunState
from ..store import ApprovalRow


def commit_plan(state: RunState) -> dict[str, Any]:
    """The exact payloads crm_commit will send; approval tokens are bound to their sha256."""
    cats = sorted({i.category for i in state.items})
    valuation = {
        "declared_value_usd": state.declared_value_usd, "invoice_value_usd": state.invoice_value_usd,
        "customs_value_usd": state.customs_value_usd, "billable_lb": state.billing.billable_lb if state.billing else None,
        "categories": cats, "review_reasons": list(state.review_reasons),
        "duties": state.duties.model_dump(mode="json") if state.duties else {},
    }
    billing = {**(state.billing.model_dump(mode="json") if state.billing else {}), "categories": cats,
               "review_reasons": list(state.review_reasons)}
    return {"apply_valuation": valuation, "create_billing_invoice": billing}


class ReviewGateAgent:
    name = "review_gate"
    label = "Human review gate"
    description = "Interrupts for a human when any review reason exists; on approval mints payload-bound HITL tokens."

    def __init__(self, signing_key: str) -> None:
        self.key = signing_key

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        appr = state.approval
        if appr and appr.decision == "reject":
            state.hold = Hold(reason=HoldReason.REJECTED_BY_REVIEWER, note=f"{appr.approver}: {appr.comment or 'rejected'}")
            state.outcome = "rejected"
            return AgentResult("hold", f"Rejected by {appr.approver}", "hold", output={"comment": appr.comment})
        if appr and appr.decision == "approve":
            state.commit_plan = commit_plan(state)
            state.approval_tokens = {
                action: mint_token(self.key, approval_id=appr.approval_id, tenant_id=state.tenant_id,
                                   package_id=state.package_id or "", action=action, payload=payload, approver=appr.approver)
                for action, payload in state.commit_plan.items()
            }
            return AgentResult("crm_commit", f"Approved by {appr.approver}; tokens minted for {len(state.approval_tokens)} write(s)",
                               output={"approval_id": appr.approval_id, "reasons": state.review_reasons})
        if not state.review_reasons:
            state.commit_plan = commit_plan(state)
            return AgentResult("crm_commit", "Straight-through: no review needed", output={})

        summary = await ctx.llm(LLMRequest(
            task="triage_summary",
            prompt=("Summarize for a courier operations reviewer, in 3 short bullet points, why this package needs "
                    "review and what to check:\n" + "\n".join(state.review_notes)),
            context={"review_reasons": state.review_reasons,
                     "facts": {"customs": state.customs_value_usd, "declared": state.declared_value_usd,
                               "bill": state.billing.total_usd if state.billing else None}},
        ))
        approval_id = f"apr_{uuid.uuid4().hex[:12]}"
        proposal = {
            "package_id": state.package_id, "client": state.client, "declared_value_usd": state.declared_value_usd,
            "invoice_value_usd": state.invoice_value_usd, "customs_value_usd": state.customs_value_usd,
            "value_source": state.value_source, "review_notes": state.review_notes,
            "items": [i.model_dump(mode="json") for i in state.items],
            "duties": state.duties.model_dump(mode="json") if state.duties else None,
            "billing": state.billing.model_dump(mode="json") if state.billing else None,
            "invoice": state.invoice.model_dump(mode="json", exclude={"lines"}) if state.invoice else None,
            "invoice_text": ((state.prealert or {}).get("invoice_text") or "")[:3000],
        }
        await ctx.engine.store.add_approval(ApprovalRow(
            id=approval_id, run_id=state.run_id, tenant_id=state.tenant_id, tracking=state.scan.tracking,
            reasons=list(state.review_reasons), summary=summary.text or (summary.data or {}).get("text", ""),
            proposal=proposal))
        await ctx.tool("crm_write", "mark_awaiting_approval", {"tenant_id": state.tenant_id,
                                                               "package_id": state.package_id,
                                                               "idempotency_key": ctx.idem("awaiting")})
        await ctx.emit("approval_requested", {"approval_id": approval_id, "reasons": state.review_reasons,
                                              "tracking": state.scan.tracking})
        return AgentResult(None, f"Waiting for human approval: {', '.join(state.review_reasons)}", "interrupt",
                           output={"approval_id": approval_id, "reasons": state.review_reasons})
