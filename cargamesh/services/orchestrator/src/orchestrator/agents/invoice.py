from __future__ import annotations

from typing import Any

from cargamesh_common.domain import HoldReason, InvoiceLine, ParsedInvoice, ReviewReason
from cargamesh_common.llm import LLMRequest
from cargamesh_common.policy import deviates

from ..engine.graph import AgentResult, NodeContext
from ..engine.state import Hold, RunState

LOW_INVOICE_CONFIDENCE = 0.6

INVOICE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "merchant": {"type": "string"},
        "invoice_no": {"type": "string"},
        "currency": {"type": "string", "description": "ISO 4217 code, e.g. USD, EUR"},
        "lines": {"type": "array", "items": {"type": "object", "properties": {
            "description": {"type": "string"}, "qty": {"type": "integer"},
            "unit_price": {"type": ["number", "null"]}, "line_total": {"type": "number"}},
            "required": ["description", "qty", "line_total"]}},
        "subtotal": {"type": ["number", "null"]},
        "discount": {"type": "number"},
        "tax": {"type": "number"},
        "shipping": {"type": "number"},
        "total": {"type": ["number", "null"]},
        "confidence": {"type": "number", "description": "0..1 how sure you are the numbers are right"},
    },
    "required": ["currency", "lines", "subtotal", "discount", "tax", "shipping", "total", "confidence"],
}

SYSTEM = (
    "You extract structured data from merchant invoices (often OCR text with errors) for a Dominican Republic "
    "courier. Copy numbers exactly as printed (fix obvious OCR confusions like O->0). Do not compute anything "
    "that is not printed. Discounts are positive numbers. Return only JSON matching the schema."
)


def normalize_llm_invoice(data: dict[str, Any], fx_table: dict[str, float]) -> ParsedInvoice:
    """LLMs extract, code computes: customs value is derived deterministically from extracted fields."""
    if "customs_value_usd" in data and data.get("parser") == "rules":
        return ParsedInvoice.model_validate(data)
    currency = (data.get("currency") or "USD").upper()
    fx = fx_table.get(currency, 1.0)
    lines = [InvoiceLine(description=str(li.get("description", ""))[:200], qty=max(1, int(li.get("qty") or 1)),
                         unit_price=li.get("unit_price"), line_total=float(li.get("line_total") or 0))
             for li in data.get("lines") or []]
    subtotal, discount = data.get("subtotal"), abs(float(data.get("discount") or 0))
    tax, shipping, total = float(data.get("tax") or 0), float(data.get("shipping") or 0), data.get("total")
    items_sum = round(sum(li.line_total for li in lines), 2)
    warnings: list[str] = []
    goods = subtotal if subtotal is not None else (items_sum if lines else
                                                   (round(total - tax - shipping + discount, 2) if total is not None else None))
    # an LLM's self-reported confidence is advisory: structural evidence caps it (never raises it)
    conf = min(float(data.get("confidence") or 0.7), 0.9)
    if not lines:
        warnings.append("no line items: goods value backed out of totals")
        conf = min(conf, 0.45)
    if subtotal is not None and lines and abs(items_sum - subtotal) > 0.02:
        warnings.append(f"items sum {items_sum:.2f} != subtotal {subtotal:.2f}")
        conf = min(conf, 0.5)
    if total is not None and goods is not None and abs(goods - discount + tax + shipping - total) > 0.05:
        warnings.append("totals do not reconcile")
        conf = min(conf, 0.5)
    customs = round(max(goods - discount, 0) * fx, 2) if goods is not None else None
    return ParsedInvoice(merchant=data.get("merchant") or "", invoice_no=data.get("invoice_no") or "",
                         currency=currency, fx_to_usd=fx, lines=lines, subtotal=subtotal, discount=discount, tax=tax,
                         shipping=shipping, total=total, customs_value_usd=customs, confidence=round(conf, 2),
                         warnings=warnings, parser="llm")


class InvoiceVerificationAgent:
    name = "invoice_verify"
    label = "Invoice verification"
    description = "Extracts the commercial invoice (clean or messy OCR) and reconciles it with the declared value."

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        rules = ctx.rules
        declared = state.declared_value_usd
        text = (state.prealert or {}).get("invoice_text")
        if not text:
            if declared is not None and declared <= rules.de_minimis_usd:
                state.customs_value_usd, state.value_source = declared, "declared"
                state.flags.append("declared_value_only")
                return AgentResult("tariff_classify", f"No invoice; declared ${declared:,.2f} ≤ de minimis — proceeding on declared value",
                                   output={"value_source": "declared"})
            state.hold = Hold(reason=HoldReason.NO_INVOICE,
                              note=f"no invoice on file; declared={declared if declared is not None else 'n/a'}")
            return AgentResult("hold", "Invoice required (value above de minimis or unknown)", "hold",
                               output={"declared_value_usd": declared})

        resp = await ctx.llm(LLMRequest(
            task="extract_invoice", system=SYSTEM, json_schema=INVOICE_SCHEMA, context={"invoice_text": text},
            prompt=f"Invoice text:\n<<<\n{text[:6000]}\n>>>\nExtract the fields.",
        ))
        inv = normalize_llm_invoice(resp.data or {}, rules.fx_to_usd)
        state.invoice = inv
        out = {"parser": f"{resp.provider}:{resp.model}", "confidence": inv.confidence, "currency": inv.currency,
               "lines": len(inv.lines), "customs_value_usd": inv.customs_value_usd, "warnings": inv.warnings}
        if inv.customs_value_usd is None:
            state.hold = Hold(reason=HoldReason.INVOICE_UNREADABLE, note="; ".join(inv.warnings) or "unreadable invoice")
            return AgentResult("hold", "Invoice unreadable — client must re-upload", "hold", out)
        state.invoice_value_usd = state.customs_value_usd = inv.customs_value_usd
        state.value_source = "invoice"
        if inv.confidence < LOW_INVOICE_CONFIDENCE:
            state.add_review(ReviewReason.LOW_INVOICE_CONFIDENCE,
                             f"invoice extraction confidence {inv.confidence:.2f} ({'; '.join(inv.warnings) or 'partial data'})")
        if deviates(inv.customs_value_usd, declared, rules):
            state.add_review(ReviewReason.VALUE_DISCREPANCY,
                             f"invoice ${inv.customs_value_usd:,.2f} vs declared ${declared:,.2f} in pre-alert")
        return AgentResult("tariff_classify",
                           f"Invoice {inv.merchant or ''} {inv.currency} → customs value ${inv.customs_value_usd:,.2f} "
                           f"(conf {inv.confidence:.2f})", output=out)
