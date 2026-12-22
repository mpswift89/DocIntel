from __future__ import annotations

from cargamesh_common.domain import HoldReason
from cargamesh_common.hitl import payload_digest
from cargamesh_common.llm import LLMRequest

from ..engine.graph import AgentResult, NodeContext
from ..engine.state import RunState

REASON_ES = {
    HoldReason.UNIDENTIFIED_CONSIGNEE: "no pudimos identificar tu casillero en la etiqueta",
    HoldReason.NO_INVOICE: "falta la factura comercial",
    HoldReason.INVOICE_UNREADABLE: "la factura no se puede leer",
    HoldReason.PROHIBITED_ITEM: "contiene mercancía prohibida para courier",
    HoldReason.REJECTED_BY_REVIEWER: "requiere revisión adicional de cumplimiento",
    HoldReason.INVALID_SCAN: "error en el escaneo del almacén",
}


class CrmCommitAgent:
    name = "crm_commit"
    label = "CRM commit"
    description = "Writes valuation and issues the courier invoice through mcp-crm-write (idempotent, token-guarded)."

    async def _write(self, state: RunState, ctx: NodeContext, action: str) -> dict | AgentResult:
        payload = state.commit_plan[action]
        res = await ctx.tool("crm_write", action, {
            "tenant_id": state.tenant_id, "package_id": state.package_id, "payload": payload,
            "idempotency_key": ctx.idem(f"{action}:{payload_digest(payload)[:12]}"),
            "approval_token": state.approval_tokens.get(action)})
        if res.get("ok"):
            return res["result"]
        if res.get("code") == "approval_required" and state.approval is None:
            # the write server's independent policy disagrees with ours: escalate to a human
            for reason in res.get("reasons", []):
                state.add_review(reason, f"mcp-crm-write requires approval for {action}: {reason}")
            return AgentResult("review_gate", f"{action} needs approval per write-server policy", output=res)
        raise RuntimeError(f"{action} rejected: {res}")

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        val = await self._write(state, ctx, "apply_valuation")
        if isinstance(val, AgentResult):
            return val
        inv = await self._write(state, ctx, "create_billing_invoice")
        if isinstance(inv, AgentResult):
            return inv
        state.billing_invoice = inv
        state.outcome = "billed_with_approval" if state.approval else "billed"
        return AgentResult("notify_client", f"Charge sheet {inv['number']} ready: US${inv['total_usd']:,.2f} (e-CF issued in the CRM)",
                           output={"invoice_id": inv["id"], "number": inv["number"], "ncf": inv["ncf"]})


class NotifyClientAgent:
    name = "notify_client"
    label = "Client notification"
    description = "Drafts the Spanish (es-DO) client message and attaches it to the package in the CRM."

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        b = state.billing
        resp = await ctx.llm(LLMRequest(
            task="draft_notification",
            system="Write a short, warm WhatsApp-style message in Dominican Spanish (es-DO). No emojis. Max 60 words.",
            prompt=(f"Client {state.client['name'] if state.client else ''}; package {state.scan.tracking} is processed. "
                    f"Total to pay US${b.total_usd:,.2f} (RD${b.total_dop:,.2f}). Tell them we will notify arrival in Santo Domingo."),
            context={"kind": "billed", "client_name": state.client["name"] if state.client else "",
                     "tracking": state.scan.tracking, "total_usd": b.total_usd, "total_dop": b.total_dop},
        ))
        text = resp.text or (resp.data or {}).get("text", "")
        state.notification = text
        await ctx.tool("crm_write", "add_package_note", {"tenant_id": state.tenant_id, "package_id": state.package_id,
                                                         "body": f"[client message draft] {text}",
                                                         "idempotency_key": ctx.idem("notify")})
        return AgentResult(None, "Client message drafted", output={"message": text})


class HoldAgent:
    name = "hold"
    label = "Hold & notify"
    description = "Writes the hold reason to the CRM and drafts the client message asking for what is missing."

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        hold = state.hold
        state.outcome = state.outcome or "held"
        if not state.package_id:
            return AgentResult(None, f"Held ({hold.reason}) — no CRM record", output={"reason": hold.reason})
        kind = "no_invoice" if hold.reason == HoldReason.NO_INVOICE else "hold"
        text = ""
        if state.client:
            resp = await ctx.llm(LLMRequest(
                task="draft_notification",
                system="Write a short, polite message in Dominican Spanish (es-DO). No emojis. Max 60 words.",
                prompt=f"Package {state.scan.tracking} is on hold because: {REASON_ES.get(hold.reason, hold.reason)}. "
                       "Explain what the client must do.",
                context={"kind": kind, "client_name": state.client["name"], "tracking": state.scan.tracking,
                         "reason_es": REASON_ES.get(hold.reason, hold.reason)},
            ))
            text = resp.text or (resp.data or {}).get("text", "")
            state.notification = text
        note = f"[{hold.reason}] {hold.note}" + (f"\n[client message draft] {text}" if text else "")
        res = await ctx.tool("crm_write", "set_package_hold", {
            "tenant_id": state.tenant_id, "package_id": state.package_id, "reason": hold.reason, "note": note,
            "idempotency_key": ctx.idem("hold")})
        if not res.get("ok"):
            raise RuntimeError(f"set_package_hold failed: {res}")
        return AgentResult(None, f"On hold: {hold.reason}", output={"reason": hold.reason, "message": text})
