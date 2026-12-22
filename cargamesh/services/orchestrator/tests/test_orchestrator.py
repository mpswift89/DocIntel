"""Orchestrator end to end, in-process: real agents + MCP servers + crm-api, rules-only LLM routing.

Covers straight-through billing, holds, HITL approve / reject / override, redelivery idempotency,
defense in depth (the write server refuses an unapproved guarded write), and the HTTP/SSE API.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from cargamesh_common.domain import ApprovalDecision
from cargamesh_evals.runner import load_cases, personalize

CASES = {c["id"]: c for c in load_cases()}


async def stage_and_run(runtime, crm_http, case_id: str):
    case = personalize(CASES[case_id], nonce=4242)
    r = await crm_http.post("/v1/admin/fixtures", json=case["fixtures"], headers={"X-Tenant-ID": case["tenant_id"]})
    r.raise_for_status()
    run_id = await runtime.engine.submit({**case["scan"], "tenant_id": case["tenant_id"]})
    await runtime.engine.execute(run_id)
    return case, run_id, await runtime.store.get_run(run_id)


async def test_straight_through_billing(runtime, crm_http, crm):
    case, _, row = await stage_and_run(runtime, crm_http, "GC10")
    assert (row.status, row.outcome) == ("completed", "billed")
    assert row.state["billing"]["total_usd"] == pytest.approx(case["expect"]["billing_total_usd"], abs=0.01)
    pkg = await crm.get_package_by_tracking("ruta-azul", case["scan"]["tracking"])
    assert pkg.status == "ready_for_dispatch" and pkg.billing_invoice_id
    assert [s["node"] for s in row.steps][-2:] == ["crm_commit", "notify_client"]


@pytest.mark.parametrize(("case_id", "reason"), [("GC27", "no_invoice"), ("GC31", "prohibited_item"), ("GC25", "unidentified_consignee")])
async def test_holds(runtime, crm_http, case_id, reason):
    _, _, row = await stage_and_run(runtime, crm_http, case_id)
    assert row.status == "held" and row.state["hold"]["reason"] == reason


async def test_execute_is_idempotent_on_redelivery(runtime, crm_http, crm):
    case, run_id, row = await stage_and_run(runtime, crm_http, "GC01")
    steps = len(row.steps)
    assert await runtime.engine.execute(run_id) == "completed"  # bus redelivery after completion is a no-op
    assert len((await runtime.store.get_run(run_id)).steps) == steps
    invoices = (await crm_http.get("/v1/billing-invoices", params={"package_id": row.state["package_id"]})).json()["items"]
    assert len(invoices) == 1


async def test_hitl_approve_with_override(runtime, crm_http, crm):
    case, run_id, row = await stage_and_run(runtime, crm_http, "GC43")
    assert row.status == "awaiting_approval"
    pkg = await crm.get_package_by_tracking("ruta-azul", case["scan"]["tracking"])
    assert pkg.status == "awaiting_approval"
    appr = await runtime.store.pending_approval_for_run(run_id)
    out = await runtime.engine.decide(appr.id, ApprovalDecision(decision="approve", approver="qa", customs_value_override_usd=95.0))
    assert out["resume_at"] == "valuation"
    await runtime.engine.execute(run_id)
    row = await runtime.store.get_run(run_id)
    assert (row.status, row.outcome, row.state["customs_value_usd"]) == ("completed", "billed_with_approval", 95.0)
    pkg = await crm.get_package_by_tracking("ruta-azul", case["scan"]["tracking"])
    assert pkg.customs_value_usd == 95.0
    with pytest.raises(ValueError):  # an approval can only be decided once
        await runtime.engine.decide(appr.id, ApprovalDecision(decision="reject"))


async def test_hitl_reject_holds_the_package(runtime, crm_http, crm):
    case, run_id, _ = await stage_and_run(runtime, crm_http, "GC36")
    appr = await runtime.store.pending_approval_for_run(run_id)
    await runtime.engine.decide(appr.id, ApprovalDecision(decision="reject", approver="qa", comment="no DG docs"))
    await runtime.engine.execute(run_id)
    row = await runtime.store.get_run(run_id)
    assert (row.status, row.outcome) == ("held", "rejected")
    pkg = await crm.get_package_by_tracking("ruta-azul", case["scan"]["tracking"])
    assert pkg.status == "on_hold" and pkg.hold_reason == "rejected_by_reviewer"


async def test_write_server_refuses_unapproved_guarded_write(runtime, crm_http):
    """Even if the orchestrator skipped review, mcp-crm-write would demand an approval token."""
    case, _, row = await stage_and_run(runtime, crm_http, "GC35")  # restricted supplements -> awaiting approval
    plan_payload = {"customs_value_usd": 59.99, "invoice_value_usd": 59.99, "categories": ["supplements"],
                    "review_reasons": [], "duties": {}}
    res = await runtime.gateway.call("crm_write", "apply_valuation", {
        "tenant_id": "ruta-azul", "package_id": row.state["package_id"], "idempotency_key": "bypass:attempt:1",
        "payload": plan_payload})
    assert res["ok"] is False and res["code"] == "approval_required"


async def test_batch_through_the_bus(runtime):
    scans = runtime.batches.demo_scans(30)
    batch_id = await runtime.batches.create("ruta-azul", scans, "test")
    for _ in range(200):
        m = await runtime.store.metrics(batch_id=batch_id)
        if m["total"] == 30 and m["finished"] + m["by_status"].get("awaiting_approval", 0) == 30:
            break
        await asyncio.sleep(0.05)
    assert m["by_status"].get("failed", 0) == 0 and m["total"] == 30
    assert runtime.bus.dead_letters == []


async def test_http_api_and_sse(crm, tmp_path):
    """Served on an ephemeral localhost port: SSE needs a real socket (ASGITransport buffers whole responses)."""
    import uvicorn
    from cargamesh_common.auth import service_token
    from cargamesh_common.llm import build_llm_router
    from cargamesh_common.settings import Settings
    from orchestrator.main import create_app
    from orchestrator.runtime import build_runtime, inprocess_gateway

    settings = Settings(llm_profile="local-rules")
    rt = build_runtime(settings, gateway=inprocess_gateway(crm), crm=crm, router=build_llm_router(settings, profile="local-rules"),
                       store_url=f"sqlite:///{tmp_path / 'api.db'}")
    server = uvicorn.Server(uvicorn.Config(create_app(rt), host="127.0.0.1", port=0, log_level="warning", lifespan="on"))
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(250):
            if server.started:
                break
            await asyncio.sleep(0.02)
        port = server.servers[0].sockets[0].getsockname()[1]
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10,
                                     headers={"X-Service-Token": service_token()}) as c:
            sysinfo = (await c.get("/v1/system")).json()
            assert sysinfo["crm_adapter"] and len(sysinfo["graph"]["nodes"]) == 11
            assert (await c.post("/v1/approvals/apr_missing/decision", json={"decision": "approve"})).status_code == 404
            run = (await c.post("/v1/runs", json={"tenant_id": "ruta-azul", "tracking": "TBA000000123123", "weight_lb": 1.2,
                                                  "consignee_label": "RA 10001 / DORAL"})).json()
            for _ in range(200):
                detail = (await c.get(f"/v1/runs/{run['run_id']}")).json()
                if detail["status"] in ("completed", "held", "awaiting_approval"):
                    break
                await asyncio.sleep(0.05)
            assert detail["steps"]
            events: list[str] = []
            async with c.stream("GET", f"/v1/runs/{run['run_id']}/events") as s:
                async for line in s.aiter_lines():
                    if line.startswith("event:"):
                        events.append(line[7:])
                    elif line.startswith("data:"):
                        json.loads(line[5:])
                        if len(events) == len(detail["steps"]) + 1:
                            break
        assert events[0] == "hello" and events.count("step") == len(detail["steps"])
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)
