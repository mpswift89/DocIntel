"""Shared fixtures: a real crm-api on a throwaway SQLite file, served in-process (no ports, no network)."""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest

CRM_KEY = "local-dev-crm-key"


@pytest.fixture
def crm_db_url(tmp_path: Path) -> Iterator[str]:
    """SQLite by default. CRM_TEST_POSTGRES_URL runs the same tests on Postgres, one throwaway database per test."""
    server = os.environ.get("CRM_TEST_POSTGRES_URL")
    if not server:
        yield f"sqlite:///{tmp_path / 'crm.db'}"
        return
    from sqlalchemy import create_engine, make_url, text

    name = f"test_{uuid.uuid4().hex[:12]}"
    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    yield make_url(server).set(database=name).render_as_string(hide_password=False)
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    admin.dispose()


@pytest.fixture
async def crm_app(crm_db_url: str) -> AsyncIterator[object]:
    from crm_api.main import create_app

    app = create_app(crm_db_url)
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def crm_http(crm_app) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=crm_app), base_url="http://crm",
                                 headers={"Authorization": f"Bearer {CRM_KEY}", "X-Tenant-ID": "ruta-azul"}) as c:
        yield c


@pytest.fixture
async def crm(crm_app):
    from cargamesh_common.crm import LocalMockCRMAdapter

    adapter = LocalMockCRMAdapter("http://crm", CRM_KEY, transport=httpx.ASGITransport(app=crm_app))
    yield adapter
    await adapter.aclose()


@pytest.fixture
async def runtime(crm, tmp_path: Path):
    """Full orchestrator runtime: real agents, the three MCP servers in-process, rules-only LLM routing."""
    from cargamesh_common.llm import build_llm_router
    from cargamesh_common.settings import Settings
    from orchestrator.runtime import build_runtime, inprocess_gateway

    logging.getLogger("cargamesh").setLevel(logging.WARNING)
    settings = Settings(llm_profile="local-rules")
    rt = build_runtime(settings, gateway=inprocess_gateway(crm), crm=crm,
                       router=build_llm_router(settings, profile="local-rules"), store_url=f"sqlite:///{tmp_path / 'runs.db'}")
    await rt.start()
    yield rt
    await rt.stop()
