"""CargaMesh local courier CRM (simulator).

Stands in for whatever cloud CRM a DR courier uses. Everything is tenant-scoped through the
X-Tenant-ID header, writes accept an Idempotency-Key (replays return the stored response, a reused
key with a different body is a 409), and every write lands in the audit log.
"""

# NOTE: no `from __future__ import annotations` here: FastAPI must resolve the closure-scoped
# Annotated dependencies and request models at definition time.
import hashlib
import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Annotated, Any

from cargamesh_common.carriers import detect_carrier, normalize_tracking
from cargamesh_common.domain import HoldReason, PackageStatus
from cargamesh_common.log import setup_logging
from cargamesh_common.secrets import get_secret_provider
from cargamesh_common.settings import get_settings
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import deps
from .db import (
    AuditRow,
    BillingInvoiceRow,
    ClientRow,
    IdempotencyRow,
    NoteRow,
    PackageRow,
    PrealertRow,
    RateCardRow,
    TenantRow,
    make_engine,
    make_sessionmaker,
    next_sequence,
    now,
)
from .lifecycle import DR_STATUSES, record_event
from .routers import admin, ai, billing, customers, packages, received
from .routers.packages import next_hawb
from .seed import create_schema, seed

log = setup_logging("crm-api")


def create_app(database_url: str | None = None, *, seed_on_start: bool = True) -> FastAPI:
    engine = make_engine(database_url)
    SessionLocal = make_sessionmaker(engine)
    settings = get_settings()
    api_key = get_secret_provider().get_or(settings.crm_api_key_secret, "")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        create_schema(engine)
        if seed_on_start:
            with SessionLocal() as db:
                log.info("seed: %s", seed(db))
        yield
        engine.dispose()

    app = FastAPI(title="CargaMesh Courier CRM", version="1.0.0", lifespan=lifespan,
                  description="Agent API (/v1/clients, /v1/packages, …: used by the CargaMesh agents) and "
                              "CRM API (/v1/crm/*, /v1/auth/*, /v1/ai/*: used by the macOS app). See docs/crm/API.md.")
    for r in (admin.router, customers.router, packages.router, billing.router, received.router, ai.router):
        app.include_router(r)
    app.state.engine = engine
    app.state.sessionmaker = SessionLocal
    app.state.api_key = api_key
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins.split(","),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ------------------------------------------------------------------ deps
    # Auth + tenant scoping live in deps.py (shared with the CRM routers). On this agent-facing API, signed-in
    # users may read; writing needs a role with packages.write (the agents' service key has every permission).
    def get_db() -> Iterator[Session]:
        with SessionLocal() as db:
            yield db

    def tenant(request: Request, t: Annotated[TenantRow, Depends(deps.tenant)]) -> TenantRow:
        p: deps.Principal = request.state.principal
        if request.method != "GET" and not p.can("packages.write"):
            raise HTTPException(403, f"your role ({p.role}) cannot write through the agent API")
        return t

    Db = Annotated[Session, Depends(get_db)]
    Tenant = Annotated[TenantRow, Depends(tenant)]
    IdemKey = Annotated[str | None, Header(alias="Idempotency-Key")]

    # ------------------------------------------------------------- helpers
    def audit(db: Session, tenant_id: str, action: str, entity: str, entity_id: str, detail: dict | None = None,
              actor: str = "agent") -> None:
        db.add(AuditRow(tenant_id=tenant_id, actor=actor, action=action, entity=entity, entity_id=entity_id,
                        detail=detail or {}))

    def idempotent(db: Session, tenant_id: str, key: str | None, body: Any, fn: Callable[[], Any],
                   status_code: int = 200) -> JSONResponse:
        """Execute fn() and store its response under (tenant, key) in the same transaction."""
        request_hash = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
        if key:
            row = db.get(IdempotencyRow, (tenant_id, key))
            if row:
                if row.request_hash != request_hash:
                    raise HTTPException(409, "Idempotency-Key reused with a different request body")
                return JSONResponse(row.response, status_code=row.status_code, headers={"Idempotent-Replay": "true"})
        result = fn()
        payload = json.loads(json.dumps(result, default=str))
        if key:
            db.add(IdempotencyRow(tenant_id=tenant_id, key=key, request_hash=request_hash,
                                  status_code=status_code, response=payload))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            row = db.get(IdempotencyRow, (tenant_id, key)) if key else None
            if row is None:
                raise HTTPException(409, "conflicting concurrent write") from None
            return JSONResponse(row.response, status_code=row.status_code, headers={"Idempotent-Replay": "true"})
        return JSONResponse(payload, status_code=status_code)

    def next_seq(db: Session, tenant_id: str, name: str) -> int:
        return next_sequence(db, tenant_id, name)

    def pkg_or_404(db: Session, t: TenantRow, package_id: str) -> PackageRow:
        row = db.get(PackageRow, package_id)
        if row is None or row.tenant_id != t.id:
            raise HTTPException(404, "package not found")
        return row

    # ---------------------------------------------------------- serializers
    def ser_tenant(r: TenantRow) -> dict:
        return {"id": r.id, "name": r.name, "city": r.city, "casillero_prefix": r.casillero_prefix,
                "ncf_prefix": r.ncf_prefix, "active": r.active}

    def ser_client(r: ClientRow) -> dict:
        return {"id": r.id, "tenant_id": r.tenant_id, "casillero": r.casillero, "name": r.name, "email": r.email,
                "phone": r.phone, "cedula": r.cedula, "tier": r.tier}

    def ser_prealert(r: PrealertRow) -> dict:
        return {"id": r.id, "tenant_id": r.tenant_id, "client_id": r.client_id, "tracking": r.tracking,
                "merchant": r.merchant, "declared_value_usd": r.declared_value_usd, "description": r.description,
                "invoice_text": r.invoice_text, "created_at": r.created_at.isoformat() + "Z"}

    def ser_package(r: PackageRow) -> dict:
        return {
            "id": r.id, "tenant_id": r.tenant_id, "tracking": r.tracking, "carrier": r.carrier,
            "client_id": r.client_id, "casillero": r.casillero, "status": r.status, "hold_reason": r.hold_reason,
            "merchant": r.merchant, "description": r.description, "weight_lb": r.weight_lb,
            "length_in": r.length_in, "width_in": r.width_in, "height_in": r.height_in,
            "billable_lb": r.billable_lb, "declared_value_usd": r.declared_value_usd,
            "invoice_value_usd": r.invoice_value_usd, "customs_value_usd": r.customs_value_usd,
            "duties_usd": r.duties_usd, "duties_detail": r.duties_detail, "categories": r.categories or [],
            "review_reasons": r.review_reasons or [], "approval_id": r.approval_id,
            "billing_total_usd": r.billing_total_usd, "billing_invoice_id": r.billing_invoice_id,
            "received_at": r.received_at.isoformat() + "Z", "updated_at": r.updated_at.isoformat() + "Z",
        }

    def ser_invoice(r: BillingInvoiceRow) -> dict:
        return {"id": r.id, "tenant_id": r.tenant_id, "package_id": r.package_id, "client_id": r.client_id,
                "number": r.number, "ncf": r.ncf, "lines": r.lines, "total_usd": r.total_usd,
                "total_dop": r.total_dop, "fx_dop_per_usd": r.fx_dop_per_usd, "status": r.status,
                "approval_id": r.approval_id, "created_at": r.created_at.isoformat() + "Z"}

    # ---------------------------------------------------------------- routes
    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "service": "crm-api"}

    @app.get("/v1/tenants")
    def list_tenants(db: Db, _: deps.Who) -> list[dict]:
        return [ser_tenant(t) for t in db.scalars(select(TenantRow).order_by(TenantRow.id))]

    @app.get("/v1/tenants/{tenant_id}")
    def get_tenant(tenant_id: str, db: Db, _: deps.Who) -> dict:
        row = db.get(TenantRow, tenant_id)
        if row is None:
            raise HTTPException(404, "tenant not found")
        return ser_tenant(row)

    # clients
    @app.get("/v1/clients")
    def list_clients(t: Tenant, db: Db, casillero: str | None = None, q: str | None = None,
                     limit: int = Query(50, le=500), offset: int = 0) -> dict:
        stmt = select(ClientRow).where(ClientRow.tenant_id == t.id)
        if casillero:
            stmt = stmt.where(func.upper(ClientRow.casillero) == casillero.upper())
        if q:
            like = f"%{q.lower()}%"
            stmt = stmt.where(or_(func.lower(ClientRow.name).like(like), func.lower(ClientRow.casillero).like(like),
                                  func.lower(ClientRow.email).like(like)))
        total = db.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = db.scalars(stmt.order_by(ClientRow.casillero).limit(limit).offset(offset))
        return {"items": [ser_client(r) for r in rows], "total": total}

    @app.get("/v1/clients/{client_id}")
    def get_client(client_id: str, t: Tenant, db: Db) -> dict:
        row = db.get(ClientRow, client_id)
        if row is None or row.tenant_id != t.id:
            raise HTTPException(404, "client not found")
        return ser_client(row)

    # pre-alertas
    class PrealertIn(BaseModel):
        client_id: str
        tracking: str
        merchant: str = ""
        declared_value_usd: float | None = None
        description: str = ""
        invoice_text: str | None = None

    @app.get("/v1/prealerts")
    def list_prealerts(t: Tenant, db: Db, tracking: str | None = None, client_id: str | None = None,
                       limit: int = Query(50, le=500)) -> dict:
        stmt = select(PrealertRow).where(PrealertRow.tenant_id == t.id)
        if tracking:
            stmt = stmt.where(PrealertRow.tracking == normalize_tracking(tracking))
        if client_id:
            stmt = stmt.where(PrealertRow.client_id == client_id)
        rows = db.scalars(stmt.order_by(PrealertRow.created_at.desc()).limit(limit))
        return {"items": [ser_prealert(r) for r in rows]}

    @app.post("/v1/prealerts", status_code=201)
    def create_prealert(body: PrealertIn, t: Tenant, db: Db, idem: IdemKey = None) -> JSONResponse:
        def do() -> dict:
            client = db.get(ClientRow, body.client_id)
            if client is None or client.tenant_id != t.id:
                raise HTTPException(404, "client not found")
            row = PrealertRow(id=f"pa_{uuid.uuid4().hex[:12]}", tenant_id=t.id,
                              **{**body.model_dump(), "tracking": normalize_tracking(body.tracking)})
            db.add(row)
            db.flush()
            audit(db, t.id, "prealert.created", "prealert", row.id, {"tracking": row.tracking}, actor="client-portal")
            return ser_prealert(row)

        return idempotent(db, t.id, idem, body.model_dump(), do, 201)

    # packages
    class PackageIn(BaseModel):
        tracking: str
        carrier: str | None = None
        client_id: str | None = None
        casillero: str | None = None
        merchant: str = ""
        description: str = ""
        weight_lb: float
        length_in: float | None = None
        width_in: float | None = None
        height_in: float | None = None
        declared_value_usd: float | None = None
        received_at: datetime | None = None

    @app.get("/v1/packages")
    def list_packages(t: Tenant, db: Db, status: str | None = None, client_id: str | None = None,
                      q: str | None = None, received_since: datetime | None = None,
                      limit: int = Query(50, le=1000), offset: int = 0) -> dict:
        stmt = select(PackageRow).where(PackageRow.tenant_id == t.id)
        if status:
            stmt = stmt.where(PackageRow.status.in_(status.split(",")))
        if client_id:
            stmt = stmt.where(PackageRow.client_id == client_id)
        if received_since:
            stmt = stmt.where(PackageRow.received_at >= received_since.replace(tzinfo=None))
        if q:
            like = f"%{q.lower()}%"
            stmt = stmt.where(or_(func.lower(PackageRow.tracking).like(like), func.lower(PackageRow.casillero).like(like),
                                  func.lower(PackageRow.description).like(like), func.lower(PackageRow.merchant).like(like)))
        total = db.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = db.scalars(stmt.order_by(PackageRow.updated_at.desc()).limit(limit).offset(offset))
        return {"items": [ser_package(r) for r in rows], "total": total}

    @app.get("/v1/packages/by-tracking/{tracking}")
    def package_by_tracking(tracking: str, t: Tenant, db: Db) -> dict:
        row = db.scalar(select(PackageRow).where(PackageRow.tenant_id == t.id,
                                                 PackageRow.tracking == normalize_tracking(tracking)))
        if row is None:
            raise HTTPException(404, "package not found")
        return ser_package(row)

    @app.get("/v1/packages/{package_id}")
    def get_package(package_id: str, t: Tenant, db: Db) -> dict:
        return ser_package(pkg_or_404(db, t, package_id))

    @app.post("/v1/packages")
    def register_package(body: PackageIn, t: Tenant, db: Db, idem: IdemKey = None) -> JSONResponse:
        def do() -> dict:
            tracking = normalize_tracking(body.tracking)
            existing = db.scalar(select(PackageRow).where(PackageRow.tenant_id == t.id, PackageRow.tracking == tracking))
            if existing:  # natural idempotency: one record per tracking number per tenant
                return ser_package(existing)
            data = body.model_dump(exclude_none=True)
            data["tracking"] = tracking
            data["carrier"] = body.carrier or detect_carrier(tracking)
            if body.received_at:
                data["received_at"] = body.received_at.replace(tzinfo=None)
            row = PackageRow(id=f"pkg_{uuid.uuid4().hex[:12]}", tenant_id=t.id, status=PackageStatus.RECEIVED_MIA, **data)
            row.hawb = next_hawb(db, t)
            if row.client_id and (client := db.get(ClientRow, row.client_id)):
                row.branch_id = client.branch_id
            db.add(row)
            db.flush()
            record_event(db, row, PackageStatus.RECEIVED_MIA, actor="agent", location="Miami, FL")
            audit(db, t.id, "package.received", "package", row.id, {"tracking": tracking}, actor="warehouse-mia")
            return ser_package(row)

        return idempotent(db, t.id, idem, body.model_dump(mode="json"), do)

    class HoldIn(BaseModel):
        reason: HoldReason  # enforced here too, not only in mcp-crm-write (defense in depth)
        note: str = ""

    @app.post("/v1/packages/{package_id}/hold")
    def hold_package(package_id: str, body: HoldIn, t: Tenant, db: Db, idem: IdemKey = None) -> JSONResponse:
        def do() -> dict:
            row = pkg_or_404(db, t, package_id)
            if row.status in (PackageStatus.BILLED, PackageStatus.READY_FOR_DISPATCH):
                raise HTTPException(409, f"cannot hold a package in status {row.status}")
            row.status, row.hold_reason = PackageStatus.ON_HOLD, body.reason
            record_event(db, row, PackageStatus.ON_HOLD, actor="agent", location="Miami, FL")
            if body.note:
                db.add(NoteRow(tenant_id=t.id, package_id=row.id, author="cargamesh-agent", body=body.note))
            audit(db, t.id, "package.hold", "package", row.id, body.model_dump())
            db.flush()
            return ser_package(row)

        return idempotent(db, t.id, idem, {"pkg": package_id, **body.model_dump()}, do)

    class StatusIn(BaseModel):
        status: PackageStatus

    @app.post("/v1/packages/{package_id}/status")
    def set_status(package_id: str, body: StatusIn, t: Tenant, db: Db, idem: IdemKey = None) -> JSONResponse:
        def do() -> dict:
            row = pkg_or_404(db, t, package_id)
            if body.status in DR_STATUSES or row.status in DR_STATUSES:
                raise HTTPException(422, "the agent API only moves packages through the Miami steps")
            previous = row.status
            row.status = body.status
            if body.status != PackageStatus.ON_HOLD:
                row.hold_reason = None
            if previous != body.status:
                record_event(db, row, body.status, actor="agent", location="Miami, FL",
                             public=body.status not in (PackageStatus.AWAITING_APPROVAL,))
            audit(db, t.id, "package.status", "package", row.id, {"from": previous, "to": body.status})
            db.flush()
            return ser_package(row)

        return idempotent(db, t.id, idem, {"pkg": package_id, **body.model_dump(mode="json")}, do)

    class ValuationIn(BaseModel):
        declared_value_usd: float | None = None
        invoice_value_usd: float | None = None
        customs_value_usd: float
        billable_lb: float | None = None
        categories: list[str] = []
        review_reasons: list[str] = []
        duties: dict[str, Any] = {}
        approval_id: str | None = None

    @app.post("/v1/packages/{package_id}/valuation")
    def apply_valuation(package_id: str, body: ValuationIn, t: Tenant, db: Db, idem: IdemKey = None) -> JSONResponse:
        def do() -> dict:
            row = pkg_or_404(db, t, package_id)
            if row.status in (PackageStatus.BILLED, PackageStatus.READY_FOR_DISPATCH):
                raise HTTPException(409, "package already billed; valuation is locked")
            row.declared_value_usd = body.declared_value_usd
            row.invoice_value_usd = body.invoice_value_usd
            row.customs_value_usd = body.customs_value_usd
            row.billable_lb = body.billable_lb
            row.categories = body.categories
            row.review_reasons = body.review_reasons
            row.duties_detail = body.duties
            row.duties_usd = float(body.duties.get("total_duties_usd", 0.0))
            row.approval_id = body.approval_id
            row.status, row.hold_reason = PackageStatus.VALUED, None
            record_event(db, row, PackageStatus.VALUED, actor="agent", location="Miami, FL")
            audit(db, t.id, "package.valued", "package", row.id,
                  {"customs_value_usd": body.customs_value_usd, "approval_id": body.approval_id})
            db.flush()
            return ser_package(row)

        return idempotent(db, t.id, idem, {"pkg": package_id, **body.model_dump()}, do)

    class NoteIn(BaseModel):
        author: str
        body: str

    @app.get("/v1/packages/{package_id}/notes")
    def list_notes(package_id: str, t: Tenant, db: Db) -> dict:
        pkg_or_404(db, t, package_id)
        rows = db.scalars(select(NoteRow).where(NoteRow.package_id == package_id).order_by(NoteRow.created_at))
        return {"items": [{"id": r.id, "author": r.author, "body": r.body, "created_at": r.created_at.isoformat() + "Z"}
                          for r in rows]}

    @app.post("/v1/packages/{package_id}/notes", status_code=201)
    def add_note(package_id: str, body: NoteIn, t: Tenant, db: Db, idem: IdemKey = None) -> JSONResponse:
        def do() -> dict:
            pkg_or_404(db, t, package_id)
            row = NoteRow(tenant_id=t.id, package_id=package_id, author=body.author, body=body.body)
            db.add(row)
            db.flush()
            return {"id": row.id, "package_id": package_id, "author": row.author, "body": row.body}

        return idempotent(db, t.id, idem, {"pkg": package_id, **body.model_dump()}, do, 201)

    # billing
    @app.post("/v1/billing-invoices", status_code=201)
    async def create_billing_invoice(request: Request, t: Tenant, db: Db, idem: IdemKey = None) -> JSONResponse:
        raw = await request.json()
        # accept both flat bodies and {package_id, billing: {...}} (generic adapter shape)
        body = {"package_id": raw.get("package_id"), **(raw.get("billing") or {}),
                **{k: v for k, v in raw.items() if k not in ("billing",)}}

        def do() -> dict:
            row = pkg_or_404(db, t, body.get("package_id") or "")
            if row.billing_invoice_id:
                raise HTTPException(409, f"package already billed ({row.billing_invoice_id})")
            if row.status != PackageStatus.VALUED:
                raise HTTPException(409, f"package must be valued before billing (status={row.status})")
            total = float(body.get("total_usd") or 0)
            if total <= 0:
                raise HTTPException(422, "total_usd must be > 0")
            seq = next_seq(db, t.id, "invoice")
            inv = BillingInvoiceRow(
                id=f"inv_{uuid.uuid4().hex[:12]}", tenant_id=t.id, package_id=row.id, client_id=row.client_id,
                # A charge sheet, not a fiscal document: the e-NCF is assigned when the e-CF is issued (crm_api.fiscal)
                number=f"{t.casillero_prefix}-{now().year}-{seq:06d}", ncf="",
                lines={k: v for k, v in body.items() if k not in ("package_id", "approval_id")},
                total_usd=total, total_dop=float(body.get("total_dop") or 0),
                fx_dop_per_usd=float(body.get("fx_dop_per_usd") or 0), approval_id=body.get("approval_id"),
            )
            db.add(inv)
            row.billing_invoice_id, row.billing_total_usd = inv.id, total
            row.status = PackageStatus.READY_FOR_DISPATCH
            record_event(db, row, PackageStatus.READY_FOR_DISPATCH, actor="agent", location="Miami, FL")
            db.flush()
            audit(db, t.id, "invoice.issued", "billing_invoice", inv.id,
                  {"package_id": row.id, "total_usd": total, "approval_id": inv.approval_id})
            return ser_invoice(inv)

        return idempotent(db, t.id, idem, body, do, 201)

    @app.get("/v1/billing-invoices")
    def list_invoices(t: Tenant, db: Db, package_id: str | None = None, limit: int = Query(50, le=500)) -> dict:
        stmt = select(BillingInvoiceRow).where(BillingInvoiceRow.tenant_id == t.id)
        if package_id:
            stmt = stmt.where(BillingInvoiceRow.package_id == package_id)
        rows = db.scalars(stmt.order_by(BillingInvoiceRow.created_at.desc()).limit(limit))
        return {"items": [ser_invoice(r) for r in rows]}

    @app.get("/v1/rate-card")
    def rate_card(t: Tenant, db: Db) -> dict:
        row = db.get(RateCardRow, t.id)
        if row is None:
            raise HTTPException(404, "no rate card")
        return row.data

    @app.get("/v1/stats")
    def stats(t: Tenant, db: Db) -> dict:
        by_status = dict(db.execute(select(PackageRow.status, func.count()).where(PackageRow.tenant_id == t.id)
                                    .group_by(PackageRow.status)).all())
        holds = dict(db.execute(select(PackageRow.hold_reason, func.count())
                                .where(PackageRow.tenant_id == t.id, PackageRow.status == PackageStatus.ON_HOLD)
                                .group_by(PackageRow.hold_reason)).all())
        since = now() - timedelta(hours=24)
        billed = db.execute(select(func.count(), func.coalesce(func.sum(BillingInvoiceRow.total_usd), 0.0))
                            .where(BillingInvoiceRow.tenant_id == t.id, BillingInvoiceRow.created_at >= since)).one()
        received_24h = db.scalar(select(func.count()).where(PackageRow.tenant_id == t.id, PackageRow.received_at >= since))
        return {
            "by_status": by_status,
            "holds_by_reason": {k or "unknown": v for k, v in holds.items()},
            "received_24h": received_24h,
            "invoices_24h": billed[0],
            "billed_usd_24h": round(float(billed[1]), 2),
            "clients": db.scalar(select(func.count()).where(ClientRow.tenant_id == t.id)),
        }

    @app.get("/v1/audit")
    def audit_log(t: Tenant, db: Db, limit: int = Query(100, le=1000), entity_id: str | None = None) -> dict:
        stmt = select(AuditRow).where(AuditRow.tenant_id == t.id)
        if entity_id:
            stmt = stmt.where(AuditRow.entity_id == entity_id)
        rows = db.scalars(stmt.order_by(AuditRow.id.desc()).limit(limit))
        return {"items": [{"id": r.id, "actor": r.actor, "action": r.action, "entity": r.entity,
                           "entity_id": r.entity_id, "detail": r.detail, "ts": r.ts.isoformat() + "Z"} for r in rows]}

    @app.post("/v1/admin/reset")
    def reset(db: Db, who: deps.Who) -> dict:
        if settings.app_env != "local" or who.kind != "service":
            raise HTTPException(403, "reset is only available locally")
        return seed(db, force=True)

    # tenant-scoped test fixture loader (used by evals to stage golden cases)
    class FixtureIn(BaseModel):
        clients: list[dict] = []
        prealerts: list[dict] = []
        packages: list[dict] = []

    @app.post("/v1/admin/fixtures")
    def load_fixtures(body: FixtureIn, t: Tenant, db: Db, who: deps.Who) -> dict:
        if settings.app_env != "local" or who.kind != "service":
            raise HTTPException(403, "fixtures are only available locally")
        for c in body.clients:
            if db.get(ClientRow, c["id"]) is None:
                db.add(ClientRow(**{**c, "tenant_id": t.id}))
        db.flush()
        for p in body.prealerts:
            if db.get(PrealertRow, p["id"]) is None:
                created = p.get("created_at")
                db.add(PrealertRow(**{**p, "tenant_id": t.id, "tracking": normalize_tracking(p["tracking"]),
                                      "created_at": datetime.fromisoformat(created.replace("Z", "+00:00")).replace(tzinfo=None) if created else now()}))
        for p in body.packages:
            if db.get(PackageRow, p["id"]) is None:
                rec = p.get("received_at")
                db.add(PackageRow(**{**p, "tenant_id": t.id,
                                     "received_at": datetime.fromisoformat(rec.replace("Z", "+00:00")).replace(tzinfo=None) if rec else now()}))
        db.commit()
        return {"clients": len(body.clients), "prealerts": len(body.prealerts), "packages": len(body.packages)}

    return app


app = create_app()


def run() -> None:
    import os

    import uvicorn

    uvicorn.run("crm_api.main:app", host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8100")))
