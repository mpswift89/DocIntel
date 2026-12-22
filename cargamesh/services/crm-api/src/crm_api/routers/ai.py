"""CargaMesh inside the CRM, plus the operations dashboard and public tracking.

The macOS app never talks to the orchestrator directly. It calls these /v1/ai/* routes on the CRM server, which
check the user's role and forward to the orchestrator (ORCHESTRATOR_URL). That gives the agents real user identity:
an approval decided in the app is signed by the reviewer's name. The web dashboard signs in to the orchestrator with
the same CRM accounts (orchestrator/auth.py).
"""

from datetime import date, datetime, timedelta
from typing import Annotated, Any

import httpx
from cargamesh_common.auth import orchestrator_headers
from cargamesh_common.domain import PackageStatus as PS
from cargamesh_common.settings import get_settings
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .. import schemas as S
from ..db import ClientRow, PackageRow, record_audit
from ..deps import Db, Principal, Tenant, require
from ..fiscal import VALID_STATUSES
from ..lifecycle import PUBLIC_TEXT
from ..models import FiscalDocumentRow, ManifestRow, PaymentRow, TrackingEventRow

router = APIRouter()
AiUser = Annotated[Principal, Depends(require("ai.use"))]
AiApprover = Annotated[Principal, Depends(require("ai.approve"))]


# ------------------------------------------------------------------------------------------------ orchestrator
def _orch(method: str, path: str, **kw) -> Any:
    settings = get_settings()
    try:  # same service auth as the rest of the platform: static token locally, Google ID token on Cloud Run
        headers = orchestrator_headers(settings.orchestrator_url)
    except Exception:  # noqa: BLE001 - no metadata server / credentials
        raise HTTPException(503, "CargaMesh: cannot authenticate to the orchestrator") from None
    try:
        r = httpx.request(method, settings.orchestrator_url.rstrip("/") + path, headers=headers, timeout=20, **kw)
    except httpx.HTTPError:
        raise HTTPException(503, "CargaMesh (orchestrator) is not reachable") from None
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise HTTPException(r.status_code if r.status_code < 500 else 502, f"CargaMesh: {detail}")
    return r.json()


def submit_scan(scan: dict[str, Any]) -> str:
    return _orch("POST", "/v1/runs", json=scan)["run_id"]


@router.get("/v1/ai/status", tags=["cargamesh"])
def ai_status(t: Tenant, _: AiUser) -> dict:
    try:
        ready = _orch("GET", "/readyz")
        metrics = _orch("GET", "/v1/metrics", params={"tenant_id": t.id})
    except HTTPException as exc:
        return {"available": False, "detail": exc.detail}
    return {"available": True, "ready": ready, "metrics": metrics}


@router.get("/v1/ai/runs", tags=["cargamesh"])
def ai_runs(t: Tenant, _: AiUser, status: str | None = None, limit: int = Query(50, le=500)) -> dict:
    params = {"tenant_id": t.id, "limit": limit, **({"status": status} if status else {})}
    return _orch("GET", "/v1/runs", params=params)


@router.get("/v1/ai/runs/{run_id}", tags=["cargamesh"])
def ai_run(run_id: str, t: Tenant, _: AiUser) -> dict:
    run = _orch("GET", f"/v1/runs/{run_id}")
    if run.get("tenant_id") not in (None, t.id):
        raise HTTPException(404, "run not found")
    return run


@router.get("/v1/ai/approvals", tags=["cargamesh"])
def ai_approvals(t: Tenant, _: AiUser, status: str = "pending") -> dict:
    return _orch("GET", "/v1/approvals", params={"tenant_id": t.id, "status": status})


class DemoBatchIn(BaseModel):
    limit: int = Field(25, ge=1, le=250)


@router.post("/v1/ai/batches/demo", tags=["cargamesh"])
def ai_demo_batch(body: DemoBatchIn, db: Db, t: Tenant, who: AiUser) -> dict:
    """Local only: send N synthetic Miami scans through the agents (fills runs and approvals to try the flow)."""
    if get_settings().app_env != "local":
        raise HTTPException(404, "Not Found")
    out = _orch("POST", "/v1/batches/demo", json={"tenant_id": t.id, "limit": body.limit})
    record_audit(db, t.id, who.actor, "ai.demo_batch", "batch", out.get("batch_id", ""), {"limit": body.limit})
    db.commit()
    return out


class DecisionIn(BaseModel):
    decision: str
    comment: str = ""
    customs_value_override_usd: float | None = None


@router.post("/v1/ai/approvals/{approval_id}/decision", tags=["cargamesh"])
def ai_decide(approval_id: str, body: DecisionIn, db: Db, t: Tenant, who: AiApprover) -> dict:
    approval = _orch("GET", f"/v1/approvals/{approval_id}")
    if approval.get("tenant_id") != t.id:
        raise HTTPException(404, "approval not found")
    out = _orch("POST", f"/v1/approvals/{approval_id}/decision",
                json={**body.model_dump(), "approver": who.name})
    record_audit(db, t.id, who.actor, f"ai.approval.{body.decision}", "approval", approval_id,
                 {"override": body.customs_value_override_usd, "comment": body.comment})
    db.commit()
    return out


# ------------------------------------------------------------------------------------------------ dashboard
@router.get("/v1/crm/dashboard", tags=["dashboard"])
def dashboard(db: Db, t: Tenant, _: Annotated[Principal, Depends(require("packages.read"))]) -> dict:
    today = date.today()
    month_start = today.replace(day=1)
    by_status = dict(db.execute(select(PackageRow.status, func.count()).where(PackageRow.tenant_id == t.id)
                                .group_by(PackageRow.status)).all())
    since = datetime.combine(today - timedelta(days=13), datetime.min.time())
    daily = {(today - timedelta(days=i)).isoformat(): 0 for i in range(13, -1, -1)}
    for (day,) in db.execute(select(PackageRow.received_at).where(PackageRow.tenant_id == t.id,
                                                                   PackageRow.received_at >= since)):
        key = day.date().isoformat()
        if key in daily:
            daily[key] += 1
    docs = list(db.scalars(select(FiscalDocumentRow).where(
        FiscalDocumentRow.tenant_id == t.id, FiscalDocumentRow.issue_date >= month_start)))
    valid = [d for d in docs if d.status in VALID_STATUSES]
    sign = lambda d: -1 if d.ecf_type == 34 else 1  # noqa: E731
    receivable = db.scalar(select(func.coalesce(func.sum(FiscalDocumentRow.total_dop - FiscalDocumentRow.paid_dop
                                                         - FiscalDocumentRow.credited_dop), 0)).where(
        FiscalDocumentRow.tenant_id == t.id, FiscalDocumentRow.ecf_type != 34,
        FiscalDocumentRow.status.in_(VALID_STATUSES)))
    collected = db.scalar(select(func.coalesce(func.sum(PaymentRow.amount_dop), 0)).where(
        PaymentRow.tenant_id == t.id, PaymentRow.paid_on >= month_start, PaymentRow.voided.is_(False)))
    open_manifests = db.scalar(select(func.count()).where(ManifestRow.tenant_id == t.id,
                                                          ManifestRow.status.not_in(("distributed",))))
    return {
        "packages_by_status": by_status,
        "received_last_14_days": [{"day": k, "count": v} for k, v in daily.items()],
        "in_miami": sum(n for s, n in by_status.items() if s in (PS.RECEIVED_MIA, PS.PREALERT_MATCHED,
                        PS.INVOICE_VERIFIED, PS.CLASSIFIED, PS.VALUED, PS.AWAITING_APPROVAL, PS.BILLED,
                        PS.READY_FOR_DISPATCH, PS.MANIFESTED)),
        "in_transit": by_status.get(PS.IN_TRANSIT, 0),
        "in_customs": by_status.get(PS.ARRIVED_DR, 0) + by_status.get(PS.IN_CUSTOMS, 0),
        "ready_for_pickup": by_status.get(PS.AT_BRANCH, 0) + by_status.get(PS.CUSTOMS_RELEASED, 0),
        "on_hold": by_status.get(PS.ON_HOLD, 0),
        "awaiting_approval": by_status.get(PS.AWAITING_APPROVAL, 0),
        "invoiced_month_dop": S.m(sum((sign(d) * d.total_dop for d in valid), start=0)),
        "itbis_month_dop": S.m(sum((sign(d) * d.itbis_dop for d in valid), start=0)),
        "collected_month_dop": S.m(collected),
        "receivable_dop": S.m(receivable),
        "invoices_pending_dgii": sum(1 for d in docs if d.status in ("signed", "sent")),
        "invoices_rejected": sum(1 for d in docs if d.status == "rejected"),
        "open_manifests": open_manifests,
        "customers": db.scalar(select(func.count()).where(ClientRow.tenant_id == t.id)),
    }


# ------------------------------------------------------------------------------------------------ public tracking
@router.get("/v1/public/track", tags=["public"])
def public_track(db: Db, tenant: str, code: str, casillero: str) -> dict:
    """Customer-facing tracking. Requires the casillero as a second factor so guías can't be enumerated."""
    p = db.scalars(select(PackageRow).where(PackageRow.tenant_id == tenant,
                                            (PackageRow.hawb == code.upper()) | (PackageRow.tracking == code.upper()))
                   ).first()
    if p is None or (p.casillero or "").upper() != casillero.strip().upper():
        raise HTTPException(404, "no package matches that guía and casillero")
    events = db.scalars(select(TrackingEventRow).where(TrackingEventRow.package_id == p.id,
                                                       TrackingEventRow.public.is_(True))
                        .order_by(TrackingEventRow.ts, TrackingEventRow.id))
    return {"hawb": p.hawb, "tracking": p.tracking, "status": p.status,
            "status_text": PUBLIC_TEXT.get(p.status, p.status), "weight_lb": p.weight_lb,
            "events": [{"status": e.status, "description": e.description, "location": e.location, "ts": S.ts(e.ts)}
                       for e in events]}
