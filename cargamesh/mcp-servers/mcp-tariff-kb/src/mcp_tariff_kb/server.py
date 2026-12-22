"""mcp-tariff-kb: hybrid RAG over DR customs rules, tariff categories and courier rate cards.

Tools are pure functions of the versioned rule set: retrieval (classify_item, search_tariff_kb),
lookups (get_category, get_rules_summary) and deterministic math (quote_duties, quote_billing).
"""

from __future__ import annotations

import asyncio
from typing import Any

from cargamesh_common.domain import ClassifiedItem, Restriction
from cargamesh_common.log import setup_logging
from cargamesh_common.mcpkit import build_http_app, serve
from cargamesh_common.pricing import quote_billing as _quote_billing
from cargamesh_common.pricing import quote_duties as _quote_duties
from cargamesh_common.rules import load_rate_cards, load_tariff_rules
from cargamesh_common.settings import get_settings
from cargamesh_common.vector import BaseEmbedder, BaseVectorStore, build_embedder, build_vector_store
from mcp.server import MCPServer
from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import JSONResponse

from .kb import TariffKB

log = setup_logging("mcp-tariff-kb")


class DutyItem(BaseModel):
    description: str
    value_usd: float
    category: str
    qty: int = 1
    confidence: float = 1.0


def create_server(store: BaseVectorStore | None = None, embedder: BaseEmbedder | None = None) -> MCPServer:
    settings = get_settings()
    rules = load_tariff_rules()
    kb = TariffKB(rules, store or build_vector_store(settings), embedder or build_embedder(settings),
                  settings.seed_dir / "tariff_kb")
    lock = asyncio.Lock()

    async def ensure() -> TariffKB:
        if not kb.ready:
            async with lock:
                if not kb.ready:
                    log.info("indexed tariff KB: %s", await kb.build())
        return kb

    mcp = MCPServer(
        "mcp-tariff-kb",
        version="0.1.0",
        instructions=(
            "Dominican Republic courier customs knowledge base (synthetic rule set). Use classify_item to map a "
            "product description to a tariff category (always check `confidence` and `restriction`), "
            "search_tariff_kb for policy questions, quote_duties for arancel/ISC/ITBIS and quote_billing for "
            "the courier's charges. Amounts are USD."
        ),
    )

    @mcp.tool()
    async def classify_item(description: str, k: int = 5) -> dict[str, Any]:
        """Rank tariff categories for a product description with hybrid (BM25 + vector) retrieval.

        Returns candidates best-first, each with hs_code, duty rates, restriction ('none'|'restricted'|
        'prohibited') and a calibrated confidence in [0,1]. Confidence below the rule set's
        low_confidence_threshold means a human should confirm the classification."""
        kb_ = await ensure()
        candidates = await kb_.classify(description, k=k)
        return {"description": description, "best": candidates[0], "candidates": candidates,
                "low_confidence_threshold": rules.low_confidence_threshold, "rules_version": rules.version}

    @mcp.tool()
    async def search_tariff_kb(query: str, k: int = 3) -> dict[str, Any]:
        """Search DR courier customs policy documents (de minimis, taxes, restricted items, invoices,
        commercial quantities, billable weight). Returns the best passages with citations (ids)."""
        kb_ = await ensure()
        return {"query": query, "hits": await kb_.search_policies(query, k=k), "disclaimer": rules.disclaimer}

    @mcp.tool()
    async def get_category(category_id: str) -> dict[str, Any]:
        """Return the full tariff rule for one category id (e.g. 'electronics', 'supplements')."""
        if category_id not in rules.categories:
            return {"ok": False, "error": f"unknown category {category_id}", "known": sorted(rules.categories)}
        return {"ok": True, "category": rules.categories[category_id].model_dump(mode="json")}

    @mcp.tool()
    async def get_rules_summary() -> dict[str, Any]:
        """Thresholds of the active rule set: de minimis, ITBIS, commercial quantity, split-shipment window,
        approval thresholds, FX table and the list of restricted/prohibited categories."""
        data = rules.model_dump(mode="json", exclude={"categories"})
        data["restricted"] = sorted(c.id for c in rules.categories.values() if c.restriction == Restriction.RESTRICTED)
        data["prohibited"] = sorted(c.id for c in rules.categories.values() if c.restriction == Restriction.PROHIBITED)
        return data

    @mcp.tool()
    async def quote_duties(items: list[DutyItem], freight_usd: float) -> dict[str, Any]:
        """Compute DR import taxes for classified items. Applies the de minimis exemption on the total
        customs value; otherwise arancel, ISC and ITBIS per line on (value + prorated freight)."""
        classified = []
        for it in items:
            c = rules.category(it.category)
            classified.append(ClassifiedItem(
                description=it.description, qty=it.qty, value_usd=it.value_usd, category=c.id, hs_code=c.hs_code,
                arancel=c.arancel, isc=c.isc, itbis_exempt=c.itbis_exempt, restriction=c.restriction,
                confidence=it.confidence))
        return _quote_duties(classified, rules, freight_usd).model_dump(mode="json")

    @mcp.tool()
    async def quote_billing(
        tenant_id: str,
        weight_lb: float,
        customs_value_usd: float,
        duties_usd: float,
        length_in: float | None = None,
        width_in: float | None = None,
        height_in: float | None = None,
    ) -> dict[str, Any]:
        """Courier charges from the tenant's rate card: billable weight (actual vs volumetric), freight,
        fuel surcharge, handling, insurance, 18% ITBIS on services, plus pass-through duties. USD and DOP."""
        card = load_rate_cards().get(tenant_id)
        if card is None:
            return {"ok": False, "error": f"no rate card for tenant {tenant_id}"}
        quote = _quote_billing(card, weight_lb=weight_lb, length_in=length_in, width_in=width_in,
                               height_in=height_in, customs_value_usd=customs_value_usd, duties_usd=duties_usd)
        return {"ok": True, "rate_card": card.model_dump(), "quote": quote.model_dump()}

    @mcp.resource("kb://rules", mime_type="application/json")
    async def rules_resource() -> str:
        """The full active tariff rule set (JSON)."""
        return rules.model_dump_json(indent=1)

    @mcp.resource("kb://policies/{policy_id}", mime_type="text/markdown")
    async def policy_resource(policy_id: str) -> str:
        """One policy document by id."""
        kb_ = await ensure()
        p = kb_.policies.get(policy_id)
        return f"# {p['title']}\n\n{p['body']}" if p else f"unknown policy {policy_id}"

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "service": "mcp-tariff-kb", "indexed": kb.ready,
                             "embedder": kb.embedder.name, "rules_version": rules.version})

    mcp.kb = kb  # type: ignore[attr-defined]  # exposed for tests / warmup
    mcp.ensure_kb = ensure  # type: ignore[attr-defined]
    return mcp


def run() -> None:
    serve(build_http_app(create_server()), 8103)


if __name__ == "__main__":
    run()
