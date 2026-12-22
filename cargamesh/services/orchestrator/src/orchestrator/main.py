"""CargaMesh orchestrator API: runs, batches, approvals, live streams (SSE + WebSocket), copilot."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from cargamesh_common.auth import verify_pubsub_push
from cargamesh_common.bus import PubSubEventBus
from cargamesh_common.domain import AgentEvent, ApprovalDecision, WarehouseScan
from cargamesh_common.log import setup_logging
from cargamesh_common.rules import load_tariff_rules, load_tenants
from cargamesh_common.settings import get_settings
from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .auth import (
    COOKIE,
    CSRF_HEADER,
    Caller,
    CrmSessions,
    Who,
    identify,
    may_use_local_sign_in,
    still_signed_in,
)
from .batch import synthesize
from .runtime import Runtime, build_runtime
from .store import approval_view, run_summary

log = setup_logging("orchestrator")


class ScanIn(WarehouseScan):
    pass


class BatchIn(BaseModel):
    tenant_id: str
    scans: list[dict[str, Any]] = Field(min_length=1, max_length=20000)


class DemoBatchIn(BaseModel):
    tenant_id: str = "ruta-azul"
    limit: int | None = Field(default=None, ge=1, le=5000)


class SyntheticBatchIn(BaseModel):
    tenant_id: str
    count: int = Field(default=100, ge=1, le=5000)
    seed: int | None = None


class ChatIn(BaseModel):
    tenant_id: str
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = None


class SignInIn(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=500)
    tenant_id: str | None = None


class LocalSignInIn(BaseModel):
    tenant_id: str | None = None


SESSION_RECHECK_S = 60  # how often open streams confirm the user is still signed in


def sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def create_app(runtime: Runtime | None = None, *, crm_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    holder: dict[str, Runtime] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        rt = runtime or build_runtime()
        holder["rt"] = rt
        await rt.start()
        log.info("orchestrator ready: env=%s llm=%s bus=%s crm=%s", rt.settings.app_env,
                 rt.router.describe()["profile"], rt.settings.bus_backend, rt.settings.crm_adapter)
        app.state.sessions = CrmSessions(rt.settings, crm_transport)
        yield
        await app.state.sessions.aclose()
        await rt.stop()

    app = FastAPI(title="CargaMesh Orchestrator", version="0.1.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=get_settings().cors_origins.split(","), allow_methods=["*"],
                       allow_headers=["*"])

    def rt() -> Runtime:
        return holder["rt"]

    async def owned_run(run_id: str, who: Caller):
        row = await rt().store.get_run(run_id)
        if row is None or not who.owns(row.tenant_id):
            raise HTTPException(404, "run not found")
        return row

    # --------------------------------------------------------------- sign-in (web dashboard)
    def signed_in(response: Response, body: dict[str, Any]) -> None:
        response.set_cookie(COOKIE, body["token"], max_age=body.get("expires_in"), path="/", httponly=True,
                            samesite="strict", secure=rt().settings.cookie_secure)

    async def session_view(request: Request, token: str) -> dict[str, Any]:
        me = await request.app.state.sessions.me(token)
        return {"user": {k: me["user"][k] for k in ("email", "full_name", "role")}, "tenant": me["tenant"],
                "permissions": me["permissions"]}

    @app.post("/v1/session")
    async def sign_in(body: SignInIn, request: Request, response: Response) -> dict[str, Any]:
        out = await request.app.state.sessions.call("POST", "/v1/auth/login", json={**body.model_dump(), "client": "dashboard"})
        signed_in(response, out)
        return await session_view(request, out["token"])

    @app.get("/v1/session/local")
    async def local_sign_in_info(request: Request) -> dict[str, Any]:
        if not may_use_local_sign_in(request, rt().settings):
            return {"available": False, "tenants": []}
        return await request.app.state.sessions.call("GET", "/v1/auth/local-session")

    @app.post("/v1/session/local")
    async def local_sign_in(body: LocalSignInIn, request: Request, response: Response) -> dict[str, Any]:
        """Development only: enter as a demo courier's admin without a password, from this machine."""
        if not may_use_local_sign_in(request, rt().settings) or CSRF_HEADER not in request.headers:
            raise HTTPException(404, "Not Found")
        out = await request.app.state.sessions.call("POST", "/v1/auth/local-session", json=body.model_dump())
        signed_in(response, out)
        return await session_view(request, out["token"])

    @app.get("/v1/session")
    async def current_session(request: Request, who: Who) -> dict[str, Any]:
        if who.kind != "user":
            return {"user": None, "tenant": None, "permissions": []}
        return await session_view(request, who.token)

    @app.delete("/v1/session")
    async def sign_out(request: Request, response: Response, who: Who) -> dict[str, bool]:
        if who.kind == "user":
            await request.app.state.sessions.call("POST", "/v1/auth/logout", token=who.token)
            request.app.state.sessions.forget(who.token)
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict", secure=rt().settings.cookie_secure)
        return {"ok": True}

    # ---------------------------------------------------------------- system
    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "service": "orchestrator"}

    @app.get("/readyz")
    async def readyz() -> dict[str, Any]:
        tools = await rt().gateway.list_tools()
        ok = all(not any(t.startswith("<unreachable") for t in ts) for ts in tools.values())
        if not ok:
            raise HTTPException(503, {"mcp": tools})
        return {"ok": True, "mcp": {k: len(v) for k, v in tools.items()}}

    @app.get("/v1/system")
    async def system(who: Who) -> dict[str, Any]:
        who.require("ai.use")
        r, s = rt(), rt().settings
        return {
            "app_env": s.app_env, "crm_adapter": s.crm_adapter, "event_bus": s.bus_backend,
            "vector_store": s.vector_backend, "secret_provider": s.secret_backend, "mcp_transport": s.mcp_transport,
            "llm": r.router.describe(), "copilot": r.copilot.describe(), "mcp_tools": await r.gateway.list_tools(),
            "graph": r.engine.graph(), "rules_version": load_tariff_rules().version,
            "rules_disclaimer": load_tariff_rules().disclaimer, "batch_concurrency": s.batch_concurrency,
        }

    @app.get("/v1/tenants")
    async def tenants(who: Who) -> list[dict[str, Any]]:
        return [t.model_dump() for t in load_tenants() if who.owns(t.id)]

    # ------------------------------------------------------------------ runs
    @app.post("/v1/runs", status_code=202)
    async def create_run(scan: ScanIn, who: Who) -> dict[str, Any]:
        who.require("packages.write").scope(scan.tenant_id)
        run_id = await rt().engine.submit(scan.model_dump(mode="json"))
        await rt().batches.enqueue_run(run_id)
        return {"run_id": run_id}

    @app.get("/v1/runs")
    async def list_runs(who: Who, tenant_id: str | None = None, status: str | None = None, batch_id: str | None = None,
                        limit: int = Query(50, le=500), offset: int = 0) -> dict[str, Any]:
        rows = await rt().store.list_runs(who.require("ai.use").scope(tenant_id), status, batch_id, limit, offset)
        return {"items": [run_summary(r) for r in rows]}

    @app.get("/v1/runs/{run_id}")
    async def get_run(run_id: str, who: Who) -> dict[str, Any]:
        row = await owned_run(run_id, who.require("ai.use"))
        return {**run_summary(row), "state": row.state, "steps": row.steps}

    @app.post("/v1/runs/{run_id}/retry", status_code=202)
    async def retry_run(run_id: str, who: Who) -> dict[str, Any]:
        row = await owned_run(run_id, who.require("packages.write"))
        if row.status != "failed":
            raise HTTPException(409, f"only failed runs can be retried (status={row.status})")
        await rt().store.save_run(run_id, status="queued", error=None)
        await rt().batches.enqueue_run(run_id)
        return {"run_id": run_id, "resume_at": row.current_node}

    async def _stream(request: Request, who: Caller, tenant_id: str | None, run_id: str | None,
                      replay: list[AgentEvent]) -> AsyncIterator[str]:
        sub = rt().hub.subscribe(tenant_id, run_id)
        try:
            yield sse("hello", {"tenant_id": tenant_id, "run_id": run_id})
            for ev in replay:
                yield sse(ev.type, ev.model_dump(mode="json"))
            checked = time.monotonic()
            while not await request.is_disconnected():
                if time.monotonic() - checked > SESSION_RECHECK_S:
                    if not await still_signed_in(request, who):
                        break
                    checked = time.monotonic()
                try:
                    ev = await asyncio.wait_for(sub.queue.get(), timeout=15)
                    yield sse(ev.type, ev.model_dump(mode="json"))
                except TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            rt().hub.unsubscribe(sub)

    @app.get("/v1/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request, who: Who) -> StreamingResponse:
        """SSE: replays the recorded trajectory, then streams live node/tool/LLM events for the run."""
        row = await owned_run(run_id, who.require("ai.use"))
        replay = [AgentEvent(type="step", tenant_id=row.tenant_id, run_id=run_id, node=s["node"], data=s)
                  for s in row.steps or []]
        return StreamingResponse(_stream(request, who, None, run_id, replay), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/v1/stream")
    async def stream(request: Request, tenant_id: str, who: Who) -> StreamingResponse:
        """SSE: every event for a tenant (runs, approvals, batches)."""
        return StreamingResponse(_stream(request, who, who.require("ai.use").scope(tenant_id), None, []), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.websocket("/v1/ws")
    async def ws(websocket: WebSocket, tenant_id: str) -> None:
        """WebSocket: live tenant event feed; clients may send {"type":"ping"} or {"type":"subscribe_run","run_id":..}."""
        try:
            who = await identify(websocket)
            who.require("ai.use").scope(tenant_id)
        except HTTPException as exc:
            await websocket.close(code=4401 if exc.status_code == 401 else 4403)
            return
        await websocket.accept()
        checked = time.monotonic()
        sub = rt().hub.subscribe(tenant_id, None)
        run_filter: set[str] = set()

        async def reader() -> None:
            while True:
                msg = await websocket.receive_json()
                if msg.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
                elif msg.get("type") == "subscribe_run":
                    run_filter.add(msg["run_id"])

        task = asyncio.create_task(reader())
        try:
            while not task.done():
                if time.monotonic() - checked > SESSION_RECHECK_S:
                    if not await still_signed_in(websocket, who):
                        break
                    checked = time.monotonic()
                try:
                    ev = await asyncio.wait_for(sub.queue.get(), timeout=20)
                except TimeoutError:
                    await websocket.send_json({"type": "heartbeat"})
                    continue
                if ev.type in ("tool_call", "llm_call") and ev.run_id not in run_filter:
                    continue  # high-volume detail only for runs the client is watching
                await websocket.send_json(ev.model_dump(mode="json"))
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            task.cancel()
            rt().hub.unsubscribe(sub)
            with contextlib.suppress(Exception):
                await websocket.close()

    # ------------------------------------------------------------- approvals
    @app.get("/v1/approvals")
    async def list_approvals(who: Who, tenant_id: str | None = None, status: str | None = "pending",
                             limit: int = Query(100, le=500)) -> dict[str, Any]:
        rows = await rt().store.list_approvals(who.require("ai.use").scope(tenant_id), status or None, limit)
        return {"items": [approval_view(a) for a in rows]}

    @app.get("/v1/approvals/{approval_id}")
    async def get_approval(approval_id: str, who: Who) -> dict[str, Any]:
        a = await rt().store.get_approval(approval_id)
        if a is None or not who.require("ai.use").owns(a.tenant_id):
            raise HTTPException(404, "approval not found")
        return approval_view(a)

    @app.post("/v1/approvals/{approval_id}/decision", status_code=202)
    async def decide(approval_id: str, decision: ApprovalDecision, who: Who) -> dict[str, Any]:
        await get_approval(approval_id, who.require("ai.approve"))
        if who.kind == "user":  # the audit trail names who signed in, not what the form said
            decision = decision.model_copy(update={"approver": who.name})
        try:
            out = await rt().engine.decide(approval_id, decision)
        except KeyError:
            raise HTTPException(404, "approval not found") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        await rt().batches.enqueue_run(out["run_id"])
        return out

    # --------------------------------------------------------------- batches
    def demo_only(who: Caller, tenant_id: str) -> None:
        if rt().settings.app_env != "local":  # never mix invented packages into a real courier's data
            raise HTTPException(404, "Not Found")
        who.require("ai.use").scope(tenant_id)

    @app.post("/v1/batches", status_code=202)
    async def create_batch(body: BatchIn, who: Who) -> dict[str, Any]:
        who.require("packages.write").scope(body.tenant_id)
        for scan in body.scans[:1]:
            WarehouseScan.model_validate({**scan, "tenant_id": body.tenant_id})
        return {"batch_id": await rt().batches.create(body.tenant_id, body.scans, "api"), "total": len(body.scans)}

    @app.post("/v1/batches/demo", status_code=202)
    async def demo_batch(body: DemoBatchIn, who: Who) -> dict[str, Any]:
        demo_only(who, body.tenant_id)
        scans = rt().batches.demo_scans(body.limit)
        return {"batch_id": await rt().batches.create(body.tenant_id, scans, "demo_file"), "total": len(scans)}

    @app.post("/v1/batches/synthetic", status_code=202)
    async def synthetic_batch(body: SyntheticBatchIn, who: Who) -> dict[str, Any]:
        demo_only(who, body.tenant_id)
        try:
            scans = await synthesize(rt().crm, body.tenant_id, body.count, body.seed)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return {"batch_id": await rt().batches.create(body.tenant_id, scans, "synthetic"), "total": len(scans)}

    @app.get("/v1/batches")
    async def list_batches(who: Who, tenant_id: str | None = None) -> dict[str, Any]:
        out = []
        for b in await rt().store.list_batches(who.require("ai.use").scope(tenant_id)):
            out.append({"id": b.id, "tenant_id": b.tenant_id, "source": b.source, "total": b.total,
                        "created_at": b.created_at.isoformat() + "Z", **await rt().store.metrics(batch_id=b.id)})
        return {"items": out}

    @app.get("/v1/batches/{batch_id}")
    async def get_batch(batch_id: str, who: Who) -> dict[str, Any]:
        mine = {b.id for b in await rt().store.list_batches(who.require("ai.use").scope(None))}
        if batch_id not in mine:
            raise HTTPException(404, "batch not found")
        return {"batch_id": batch_id, **await rt().store.metrics(batch_id=batch_id)}

    @app.get("/v1/metrics")
    async def metrics(who: Who, tenant_id: str | None = None) -> dict[str, Any]:
        return await rt().store.metrics(tenant_id=who.require("ai.use").scope(tenant_id))

    # ------------------------------------------------- CRM views (via MCP read)
    @app.get("/v1/crm/packages")
    async def crm_packages(who: Who, tenant_id: str, status: str | None = None, q: str | None = None,
                           limit: int = Query(50, le=200)) -> dict[str, Any]:
        return await rt().gateway.call("crm_read", "list_packages",
                                       {"tenant_id": who.require("packages.read").scope(tenant_id), "status": status,
                                        "query": q, "limit": limit})

    @app.get("/v1/crm/stats")
    async def crm_stats(who: Who, tenant_id: str) -> dict[str, Any]:
        return await rt().gateway.call("crm_read", "get_ops_stats",
                                       {"tenant_id": who.require("packages.read").scope(tenant_id)})

    @app.get("/v1/kb/search")
    async def kb_search(_: Who, q: str, k: int = 3) -> dict[str, Any]:
        return await rt().gateway.call("tariff_kb", "search_tariff_kb", {"query": q, "k": k})

    @app.get("/v1/kb/classify")
    async def kb_classify(_: Who, description: str) -> dict[str, Any]:
        return await rt().gateway.call("tariff_kb", "classify_item", {"description": description, "k": 5})

    # ---------------------------------------------------------------- copilot
    @app.post("/v1/copilot/chat")
    async def copilot_chat(body: ChatIn, who: Who) -> StreamingResponse:
        who.require("ai.use").require("packages.read").scope(body.tenant_id)

        async def gen() -> AsyncIterator[str]:
            async for ev in rt().copilot.chat(body.tenant_id, body.message, body.session_id):
                yield sse(ev["type"], ev)

        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    # ------------------------------------------------------------------ evals
    @app.get("/v1/evals/latest")
    async def evals_latest(_: Who) -> dict[str, Any]:
        path = rt().settings.data_dir.parent / "evals" / "reports" / "latest.json"
        if not path.exists():
            raise HTTPException(404, "no eval report yet — run `make evals`")
        report = json.loads(path.read_text("utf-8"))
        bench = path.with_name("benchmark.json")
        if bench.exists():
            report["benchmark"] = json.loads(bench.read_text("utf-8"))
        return report

    # ------------------------------------------------------- GCP Pub/Sub push
    @app.post("/internal/pubsub/push", status_code=204)
    async def pubsub_push(request: Request) -> None:
        ok, why = await asyncio.to_thread(verify_pubsub_push, request.headers.get("authorization"))
        if not ok:
            raise HTTPException(401, f"pubsub push rejected: {why}")
        topic, payload = PubSubEventBus.decode_push(await request.json())
        await rt().bus.dispatch_push(topic, payload)

    return app


app = create_app()


def run() -> None:
    import uvicorn

    uvicorn.run("orchestrator.main:app", host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")),
                log_level="warning")
