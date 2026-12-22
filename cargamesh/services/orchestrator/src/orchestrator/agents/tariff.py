from __future__ import annotations

from typing import Any

from cargamesh_common.domain import ClassifiedItem, Restriction
from cargamesh_common.llm import LLMRequest

from ..engine.graph import AgentResult, NodeContext
from ..engine.state import RunState

CLASSIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "category": {"type": "string"},
        "confidence": {"type": "number"},
        "rationale": {"type": "string"},
    },
    "required": ["category", "confidence", "rationale"],
}
SYSTEM = (
    "You are a Dominican Republic customs classification assistant. Pick the single best tariff category for the "
    "product from the candidate list ONLY (use its `category` id). If the description is too vague to classify, "
    "pick 'general' if offered, with low confidence. Return JSON."
)
MAX_LINES = 20


class TariffClassificationAgent:
    name = "tariff_classify"
    label = "Tariff classification"
    description = "Classifies each invoice line into a DR tariff category via hybrid RAG (BM25 + vectors) + LLM routing."

    async def run(self, state: RunState, ctx: NodeContext) -> AgentResult:
        customs = state.customs_value_usd or 0.0
        lines: list[tuple[str, int, float]] = []
        if state.invoice and state.invoice.lines:
            fx = state.invoice.fx_to_usd
            raw = [(li.description, li.qty, li.line_total * fx) for li in state.invoice.lines[:MAX_LINES]]
            gross = sum(v for *_, v in raw)
            scale = customs / gross if gross else 0.0  # allocates invoice discounts proportionally
            lines = [(d, q, round(v * scale, 2)) for d, q, v in raw]
        else:
            desc = (state.prealert or {}).get("description") or state.scan.description or "unspecified merchandise"
            lines = [(desc, 1, round(customs, 2))]

        items: list[ClassifiedItem] = []
        details = []
        for desc, qty, value in lines:
            kb = await ctx.tool("tariff_kb", "classify_item", {"description": desc, "k": 5})
            candidates = kb["candidates"]
            slim = [{k: c[k] for k in ("category", "name", "hs_code", "restriction", "confidence", "matched")} for c in candidates]
            resp = await ctx.llm(LLMRequest(
                task="classify_item", system=SYSTEM, json_schema=CLASSIFY_SCHEMA,
                context={"candidates": slim, "allowed_categories": [c["category"] for c in candidates]},
                prompt=f"Product: {desc}\nCandidates:\n" + "\n".join(
                    f"- {c['category']}: {c['name']} (HS {c['hs_code']}, retrieval confidence {c['confidence']})" for c in slim),
            ))
            chosen_id = (resp.data or {}).get("category", candidates[0]["category"])
            chosen = next((c for c in candidates if c["category"] == chosen_id), candidates[0])
            conf = float((resp.data or {}).get("confidence", chosen["confidence"]))
            if resp.provider != "rules":  # never let a model be more confident than the evidence allows
                conf = round(min(conf, max(chosen["confidence"], 0.5) + 0.25), 3)
            items.append(ClassifiedItem(
                description=desc, qty=qty, value_usd=value, category=chosen["category"], hs_code=chosen["hs_code"],
                arancel=chosen["arancel"], isc=chosen["isc"], itbis_exempt=chosen["itbis_exempt"],
                restriction=Restriction(chosen["restriction"]), restriction_note=chosen.get("restriction_note", ""),
                confidence=conf, evidence=chosen.get("matched", [])[:6]))
            details.append({"description": desc[:60], "category": chosen["category"], "hs": chosen["hs_code"],
                            "confidence": conf, "by": resp.provider})
        state.items = items
        cats = sorted({i.category for i in items})
        return AgentResult("compliance", f"{len(items)} line(s) → {', '.join(cats)}", output={"items": details})
