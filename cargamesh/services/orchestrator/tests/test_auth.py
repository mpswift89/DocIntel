"""Sign-in and tenant isolation of the orchestrator, against the real CRM server in process."""

from __future__ import annotations

import httpx
import pytest
from cargamesh_common.auth import service_token
from cargamesh_common.llm import build_llm_router
from cargamesh_common.settings import Settings, get_settings
from orchestrator.auth import COOKIE
from orchestrator.main import create_app
from orchestrator.runtime import build_runtime, inprocess_gateway

WRITE = {"X-CargaMesh-Request": "1"}


@pytest.fixture
async def app(crm, crm_app, tmp_path):
    s = Settings(llm_profile="local-rules")
    rt = build_runtime(s, gateway=inprocess_gateway(crm), crm=crm, router=build_llm_router(s, profile="local-rules"),
                       store_url=f"sqlite:///{tmp_path / 'runs.db'}")
    app = create_app(rt, crm_transport=httpx.ASGITransport(app=crm_app))
    async with app.router.lifespan_context(app):
        yield app


def browser(app, host="127.0.0.1") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(host, 5000)), base_url="http://ops")


async def sign_in(c: httpx.AsyncClient, tenant: str) -> dict:
    r = await c.post("/v1/session/local", headers=WRITE, json={"tenant_id": tenant})
    assert r.status_code == 200, r.text
    return r.json()


def test_every_api_route_asks_who_is_calling(app):
    """A new route without `who: Who` must not slip in unnoticed."""
    open_routes = {"/v1/session", "/v1/session/local"}

    def asks(dep) -> bool:
        return any(d.call.__name__ == "identify" or asks(d) for d in dep.dependencies)

    unguarded = {r.path for r in app.routes if hasattr(r, "dependant") and r.path.startswith("/v1") and not asks(r.dependant)
                 and r.path != "/v1/ws"}  # the WebSocket identifies inside the handler: tested below
    assert unguarded - open_routes == {p for p in unguarded if "pubsub" in p}


async def test_strangers_get_401(app):
    async with browser(app) as c:
        for path in ("/v1/system", "/v1/runs", "/v1/approvals", "/v1/metrics", "/v1/crm/packages?tenant_id=ruta-azul"):
            assert (await c.get(path)).status_code == 401, path
        assert (await c.get("/v1/runs", headers={"X-Service-Token": ""})).status_code == 401
        assert (await c.get("/v1/runs", headers={"X-Service-Token": "wrong"})).status_code == 401
        assert (await c.get("/v1/runs", headers={"X-Service-Token": service_token()})).status_code == 200


async def test_password_sign_in_sets_a_safe_cookie_and_sign_out_ends_it(app):
    import json
    demo = json.loads((get_settings().seed_dir / "crm_demo.json").read_text())["demo_password"]
    async with browser(app, "203.0.113.9") as c:
        assert (await c.post("/v1/session", json={"email": "admin@ruta-azul.example.com", "password": "no"})).status_code == 401
        r = await c.post("/v1/session", json={"email": "admin@ruta-azul.example.com", "password": demo})
        assert r.status_code == 200 and r.json()["tenant"]["id"] == "ruta-azul" and "token" not in r.text
        flags = r.headers["set-cookie"].lower()
        assert "httponly" in flags and "samesite=strict" in flags
        token = c.cookies[COOKIE]
        assert (await c.delete("/v1/session", headers=WRITE)).status_code == 200
        assert (await c.get("/v1/runs", headers={"Authorization": f"Bearer {token}"})).status_code == 401  # really revoked


async def test_local_sign_in_is_for_this_machine_only(app):
    async with browser(app, "203.0.113.9") as c:
        assert (await c.get("/v1/session/local")).json() == {"available": False, "tenants": []}
        assert (await c.post("/v1/session/local", headers=WRITE, json={})).status_code == 404


async def test_users_stay_inside_their_tenant(app):
    async with browser(app) as c, browser(app) as other:
        await sign_in(c, "ruta-azul")
        await sign_in(other, "ambar-box")
        scan = {"tenant_id": "ruta-azul", "tracking": "TBA000000123123", "weight_lb": 1.2, "consignee_label": "RA 10001 / DORAL"}
        assert (await c.post("/v1/runs", json=scan)).status_code == 403  # no CSRF header
        assert (await other.post("/v1/runs", headers=WRITE, json=scan)).status_code == 403  # another tenant's package
        run = (await c.post("/v1/runs", headers=WRITE, json=scan)).json()["run_id"]
        assert (await c.get(f"/v1/runs/{run}")).status_code == 200
        assert (await other.get(f"/v1/runs/{run}")).status_code == 404
        assert (await other.get(f"/v1/runs/{run}/events")).status_code == 404
        assert (await other.get("/v1/runs", params={"tenant_id": "ruta-azul"})).status_code == 403
        assert (await other.get("/v1/runs")).json()["items"] == []
        assert [t["id"] for t in (await other.get("/v1/tenants")).json()] == ["ambar-box"]
        assert (await other.get("/v1/crm/packages", params={"tenant_id": "ruta-azul"})).status_code == 403
        assert (await other.post("/v1/copilot/chat", headers=WRITE,
                                 json={"tenant_id": "ruta-azul", "message": "hola"})).status_code == 403


async def test_approver_is_the_signed_in_user_not_the_form(app):
    import asyncio
    async with browser(app) as c, browser(app) as other:
        await sign_in(c, "ruta-azul")
        await sign_in(other, "ambar-box")
        r = await c.post("/v1/batches/demo", headers=WRITE, json={"tenant_id": "ruta-azul", "limit": 40})
        assert r.status_code == 202, r.text
        for _ in range(200):
            pending = (await c.get("/v1/approvals", params={"status": "pending"})).json()["items"]
            if pending:
                break
            await asyncio.sleep(0.05)
        url = f"/v1/approvals/{pending[0]['id']}"
        body = {"decision": "reject", "approver": "somebody-else", "comment": "test"}
        assert (await other.post(f"{url}/decision", headers=WRITE, json=body)).status_code == 404
        assert (await c.post(f"{url}/decision", headers=WRITE, json=body)).status_code == 202
        decided = (await c.get(url)).json()
        assert decided["decision"]["approver"] == "admin@ruta-azul.example.com"


def test_websocket_needs_a_session(crm, crm_app, tmp_path):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    s = Settings(llm_profile="local-rules")
    rt = build_runtime(s, gateway=inprocess_gateway(crm), crm=crm, router=build_llm_router(s, profile="local-rules"),
                       store_url=f"sqlite:///{tmp_path / 'ws.db'}")
    with TestClient(create_app(rt, crm_transport=httpx.ASGITransport(app=crm_app)), client=("127.0.0.1", 1)) as c:
        with pytest.raises(WebSocketDisconnect) as e, c.websocket_connect("/v1/ws?tenant_id=ruta-azul"):
            pass
        assert e.value.code == 4401
        assert c.post("/v1/session/local", headers=WRITE, json={"tenant_id": "ruta-azul"}).status_code == 200
        for tenant, headers in (("ambar-box", {}), ("ruta-azul", {"origin": "https://evil.example.com"})):
            with pytest.raises(WebSocketDisconnect) as e, c.websocket_connect(f"/v1/ws?tenant_id={tenant}", headers=headers):
                pass
            assert e.value.code == 4403
        with c.websocket_connect("/v1/ws?tenant_id=ruta-azul", headers={"origin": "http://testserver"}) as ws:
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] in ("pong", "hello", "heartbeat")
