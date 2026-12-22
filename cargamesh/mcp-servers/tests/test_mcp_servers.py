"""MCP servers over the real MCP protocol (in-memory transport): tool contracts, guarded writes, HTTP auth."""

from __future__ import annotations

import httpx
import pytest
from cargamesh_common.hitl import mint_token
from mcp import Client
from mcp_crm_read.server import create_server as read_server
from mcp_crm_write.server import create_server as write_server
from mcp_tariff_kb.server import create_server as kb_server

T = "ruta-azul"
KEY = "test-signing-key"


async def call(client: Client, tool: str, args: dict) -> dict:
    r = await client.call_tool(tool, args)
    assert not r.is_error, r.content
    return r.structured_content


@pytest.fixture(scope="module")
def kb():
    # the server (index build) is shared; each test opens its own client session in its own task
    from cargamesh_common.vector import HashingEmbedder, LocalVectorStore

    return kb_server(LocalVectorStore(), HashingEmbedder())


@pytest.mark.parametrize(("desc", "category", "restricted"), [
    ("Whey Protein Powder 5lb", "supplements", True),
    ("Laptop 15.6in Core i7 16GB", "computers", False),
    ("Power Bank 20000mAh", "batteries_lithium", True),
    ("Camiseta de algodón", "apparel", False),
])
async def test_classify_item(kb, desc, category, restricted):
    async with Client(kb) as c:
        out = (await call(c, "classify_item", {"description": desc}))["best"]
    assert out["category"] == category
    assert (out["restriction"] != "none") is restricted
    assert 0 < out["confidence"] <= 1 and out["matched"]


async def test_policy_search_and_duty_quote(kb):
    async with Client(kb) as c:
        hits = await call(c, "search_tariff_kb", {"query": "fraccionamiento envios 72 horas", "k": 3})
        q = await call(c, "quote_duties", {"items": [{"description": "TV", "value_usd": 450, "category": "electronics"}], "freight_usd": 90})
    assert hits["hits"][0]["id"] == "policy-de-minimis"  # the split-shipment rule lives in the de minimis policy
    assert q["total_duties_usd"] == 148.18


async def test_read_server_resolves_messy_labels_and_reports_crm_errors(crm):
    async with Client(read_server(crm)) as c:
        tools = {t.name for t in (await c.list_tools()).tools}
        assert {"resolve_consignee", "find_related_shipments", "get_ops_stats"} <= tools
        out = await call(c, "resolve_consignee", {"tenant_id": T, "consignee_label": "ATTN ra10005 MARIA / DORAL"})
        assert out["client"]["casillero"] == "RA-10005"
        err = await call(c, "get_tenant", {"tenant_id": "does-not-exist"})
        assert err.get("ok") is False or err.get("tenant") is None


async def test_write_server_guards(crm):
    async with Client(write_server(crm, signing_key=KEY)) as c:
        short = await call(c, "register_package", {"tenant_id": T, "idempotency_key": "x", "tracking": "1Z999AA10123456784", "weight_lb": 2})
        assert short["ok"] is False
        reg = await call(c, "register_package", {"tenant_id": T, "idempotency_key": "test:reg:0001", "tracking": "1Z999AA10123456784",
                                                 "weight_lb": 2, "client_id": "cl_ruta-azul_10001"})
        pid = reg["result"]["id"]
        bad_hold = await call(c, "set_package_hold", {"tenant_id": T, "package_id": pid, "reason": "nope", "note": "", "idempotency_key": "test:hold:01"})
        assert bad_hold["ok"] is False and "no_invoice" in bad_hold["allowed"]

        payload = {"customs_value_usd": 50.0, "invoice_value_usd": 50.0, "categories": ["supplements"], "review_reasons": [], "duties": {}}
        args = {"tenant_id": T, "package_id": pid, "idempotency_key": "test:val:0001", "payload": payload}
        need = await call(c, "apply_valuation", args)
        assert need["code"] == "approval_required" and "restricted_item" in need["reasons"]

        # a token for a different payload is refused; the right one goes through and is recorded
        wrong = mint_token(KEY, approval_id="apr_x", tenant_id=T, package_id=pid, action="apply_valuation",
                           payload={**payload, "customs_value_usd": 5.0}, approver="qa")
        assert (await call(c, "apply_valuation", {**args, "approval_token": wrong}))["ok"] is False
        good = mint_token(KEY, approval_id="apr_ok", tenant_id=T, package_id=pid, action="apply_valuation", payload=payload, approver="qa")
        done = await call(c, "apply_valuation", {**args, "approval_token": good})
        assert done["ok"] is True
        assert (await crm.get_package(T, pid)).status == "valued"

        blocked = await call(c, "apply_valuation", {**args, "idempotency_key": "test:val:0002",
                                                    "payload": {**payload, "categories": ["firearms"]}, "approval_token": good})
        assert blocked["code"] == "blocked"


async def test_http_transport_requires_service_token():
    from cargamesh_common.mcpkit import build_http_app

    app = build_http_app(kb_server())
    async with app.router.lifespan_context(app) if hasattr(app, "router") else _null():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:8103") as h:
            assert (await h.get("/healthz")).status_code == 200
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            hdrs = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
            assert (await h.post("/mcp", json=body, headers=hdrs)).status_code == 401


class _null:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False
