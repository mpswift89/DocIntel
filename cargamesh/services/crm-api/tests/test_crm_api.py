"""crm-api: auth, tenant scoping, Idempotency-Key semantics, billing rules, audit trail."""

from __future__ import annotations

import httpx


async def _register(c: httpx.AsyncClient, tracking: str, key: str | None = "k-reg-1", weight: float = 2.0):
    headers = {"Idempotency-Key": key} if key else {}
    return await c.post("/v1/packages", json={"tracking": tracking, "weight_lb": weight, "client_id": "cl_ruta-azul_10001"},
                        headers=headers)


async def test_auth_and_tenant_header_required(crm_app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=crm_app), base_url="http://crm") as c:
        assert (await c.get("/healthz")).status_code == 200
        assert (await c.get("/v1/clients", headers={"X-Tenant-ID": "ruta-azul"})).status_code == 401
        r = await c.get("/v1/clients", headers={"Authorization": "Bearer local-dev-crm-key", "X-Tenant-ID": "nope"})
        assert r.status_code == 404


async def test_idempotency_replay_and_conflict(crm_http):
    first = await _register(crm_http, "TBA000000000101")
    replay = await _register(crm_http, "TBA000000000101")
    assert first.status_code == replay.status_code
    assert replay.headers.get("Idempotent-Replay") == "true" and replay.json()["id"] == first.json()["id"]
    conflict = await _register(crm_http, "TBA000000000101", weight=9.9)
    assert conflict.status_code == 409


async def test_register_is_naturally_idempotent_per_tracking(crm_http):
    a = await _register(crm_http, "TBA000000000102", key="k-a")
    b = await _register(crm_http, "TBA000000000102", key="k-b")
    assert a.json()["id"] == b.json()["id"]


async def test_billing_requires_valuation_and_numbers_invoices(crm_http):
    pkg = (await _register(crm_http, "TBA000000000103")).json()
    bill = {"package_id": pkg["id"], "total_usd": 10.0, "total_dop": 605.0, "fx_dop_per_usd": 60.5}
    r = await crm_http.post("/v1/billing-invoices", json=bill, headers={"Idempotency-Key": "k-bill-early"})
    assert r.status_code == 409 and "valued" in r.json()["detail"]
    val = {"declared_value_usd": 10, "invoice_value_usd": 10, "customs_value_usd": 10, "billable_lb": 2,
           "categories": ["toys"], "review_reasons": [], "duties": {"total_duties_usd": 0}}
    assert (await crm_http.post(f"/v1/packages/{pkg['id']}/valuation", json=val, headers={"Idempotency-Key": "k-val"})).status_code == 200
    r = await crm_http.post("/v1/billing-invoices", json={"package_id": pkg["id"], "billing": {**bill, "package_id": None}},
                            headers={"Idempotency-Key": "k-bill"})
    assert r.status_code == 201, r.text
    inv = r.json()
    assert inv["number"].startswith("RA-") and inv["ncf"] == ""  # charge sheet; the e-NCF comes with the e-CF
    pkg_after = (await crm_http.get(f"/v1/packages/{pkg['id']}")).json()
    assert pkg_after["status"] == "ready_for_dispatch" and pkg_after["billing_total_usd"] == 10.0
    audit = (await crm_http.get("/v1/audit", params={"limit": 5})).json()["items"]
    assert audit[0]["action"] == "invoice.issued"


async def test_invalid_hold_reason_is_rejected(crm_http):
    pkg = (await _register(crm_http, "TBA000000000104")).json()
    r = await crm_http.post(f"/v1/packages/{pkg['id']}/hold", json={"reason": "because", "note": "x"})
    assert r.status_code == 422


async def test_fixtures_endpoint_stages_eval_data(crm_http):
    r = await crm_http.post("/v1/admin/fixtures", json={
        "clients": [{"id": "cl_fx_1", "casillero": "RA-77777", "name": "Fixture Client", "email": "", "phone": "", "cedula": "", "tier": "standard"}],
        "prealerts": [], "packages": []})
    assert r.status_code == 200
    assert (await crm_http.get("/v1/clients", params={"casillero": "RA-77777"})).json()["items"][0]["id"] == "cl_fx_1"
