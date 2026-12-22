"""Out-of-the-box local mode: passwordless sign-in for the Mac app (local + loopback only) and legacy DB handling."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx
import pytest


def client(app, host: str = "127.0.0.1") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(host, 50000)), base_url="http://crm")


async def test_local_session_signs_in_as_admin_from_loopback(crm_app):
    async with client(crm_app) as c:
        info = (await c.get("/v1/auth/local-session")).json()
        assert info["available"] and {"id": "ruta-azul", "name": "Ruta Azul Courier (demo)"} in info["tenants"]
        r = await c.post("/v1/auth/local-session", json={"tenant_id": "ambar-box"})
        assert r.status_code == 200 and r.json()["tenant"]["id"] == "ambar-box"
        me = await c.get("/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['token']}"})
        assert me.json()["role"] == "admin" and me.json()["tenant"]["id"] == "ambar-box"
        assert [t["id"] for t in info["tenants"]][0] == "ruta-azul"  # seed order, not alphabetical
        default = await c.post("/v1/auth/local-session", json={})
        assert default.status_code == 200 and default.json()["tenant"]["id"] == "ruta-azul"


async def test_local_session_refused_from_network(crm_app):
    async with client(crm_app, host="192.168.1.50") as c:
        assert (await c.get("/v1/auth/local-session")).json() == {"available": False, "tenants": []}
        assert (await c.post("/v1/auth/local-session", json={})).status_code == 404


async def test_local_session_refused_outside_local(crm_app, monkeypatch):
    from cargamesh_common.settings import get_settings

    monkeypatch.setattr(get_settings(), "app_env", "gcp")
    async with client(crm_app) as c:
        assert (await c.post("/v1/auth/local-session", json={})).status_code == 404
    monkeypatch.setattr(get_settings(), "app_env", "local")
    monkeypatch.setattr(get_settings(), "crm_local_autologin", False)
    async with client(crm_app) as c:
        assert (await c.post("/v1/auth/local-session", json={})).status_code == 404


async def test_pre_migration_local_db_is_moved_aside_not_deleted(tmp_path: Path):
    from crm_api.main import create_app

    db = tmp_path / "crm.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE tenants (id TEXT PRIMARY KEY)")  # a schema from before migrations existed
    con.execute("INSERT INTO tenants VALUES ('old')")
    con.commit()
    con.close()
    app = create_app(f"sqlite:///{db}")
    async with app.router.lifespan_context(app):
        async with client(app) as c:
            assert (await c.post("/v1/auth/local-session", json={})).status_code == 200
    backups = [p for p in tmp_path.iterdir() if p.name.startswith("crm.db.pre-migrations-") and p.suffix == ".bak"]  # noqa: ASYNC240
    assert len(backups) == 1
    assert sqlite3.connect(backups[0]).execute("SELECT id FROM tenants").fetchall() == [("old",)]


def test_legacy_non_local_db_is_never_touched(tmp_path: Path, monkeypatch):
    from cargamesh_common.settings import get_settings
    from crm_api.db import make_engine
    from crm_api.migrate import LegacySchemaError
    from crm_api.seed import create_schema

    db = tmp_path / "crm.db"
    sqlite3.connect(db).execute("CREATE TABLE tenants (id TEXT PRIMARY KEY)").connection.commit()
    monkeypatch.setattr(get_settings(), "app_env", "gcp")
    with pytest.raises(LegacySchemaError):
        create_schema(make_engine(f"sqlite:///{db}"))
    assert db.exists() and not list(tmp_path.glob("*.bak"))


async def test_demo_batch_is_local_only_and_proxied(crm_app, monkeypatch):
    """The Mac app's "Procesar lote de prueba" button: forwarded to the orchestrator locally, 404 anywhere else."""
    from cargamesh_common.settings import get_settings
    from crm_api.routers import ai

    calls = []
    monkeypatch.setattr(ai, "_orch", lambda method, path, **kw: calls.append((method, path, kw)) or {"batch_id": "b1", "total": 7})
    async with client(crm_app) as c:
        token = (await c.post("/v1/auth/local-session", json={})).json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        r = await c.post("/v1/ai/batches/demo", json={"limit": 7}, headers=h)
        assert r.status_code == 200 and r.json() == {"batch_id": "b1", "total": 7}
        assert calls == [("POST", "/v1/batches/demo", {"json": {"tenant_id": "ruta-azul", "limit": 7}})]
        assert (await c.post("/v1/ai/batches/demo", json={"limit": 999}, headers=h)).status_code == 422
        monkeypatch.setattr(get_settings(), "app_env", "gcp")
        assert (await c.post("/v1/ai/batches/demo", json={"limit": 7}, headers=h)).status_code == 404
    assert len(calls) == 1
