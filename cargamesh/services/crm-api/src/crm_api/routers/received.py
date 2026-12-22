"""e-CF receiver.

Public services other electronic issuers and DGII call, under the base URL registered in DGII's directory
(`https://<crm host>/ecf/<tenant id>`). Paths are matched without case, as DGII's receiver standard asks:

    GET  /ecf/{tenant}/fe/autenticacion/api/semilla
    POST /ecf/{tenant}/fe/autenticacion/api/validacioncertificado
    POST /ecf/{tenant}/fe/recepcion/api/ecf               → signed ARECF
    POST /ecf/{tenant}/fe/aprobacioncomercial/api/ecf

and the staff side, `/v1/crm/received-ecf`: list what arrived, approve or reject it, turn it into a 606 expense.
"""

from typing import Annotated, Any
from xml.sax.saxutils import escape

from cargamesh_common.settings import get_settings
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select

from .. import fiscal, receiver
from .. import schemas as S
from ..db import TenantRow, record_audit
from ..deps import Db, Principal, Tenant, require
from ..models import ReceivedEcfRow

router = APIRouter()
Reader = Annotated[Principal, Depends(require("invoices.read"))]
Bookkeeper = Annotated[Principal, Depends(require("expenses.write"))]


# ------------------------------------------------------------------------------------------------ public services
def _company(db, tenant_id: str) -> TenantRow:
    t = db.get(TenantRow, tenant_id)
    if t is None or not t.active:
        raise HTTPException(404, "Not Found")
    return t


async def _upload(request: Request) -> bytes:
    """The multipart file named `xml` (any case). The size is checked before reading."""
    limit = get_settings().ecf_max_upload_mb * 1024 * 1024
    size = request.headers.get("content-length", "")
    if not size.isdigit():
        raise HTTPException(411, "Content-Length required")
    if int(size) > limit:
        raise HTTPException(413, "archivo demasiado grande")
    async with request.form(max_files=1, max_fields=5) as form:
        for name, value in form.multi_items():
            if name.lower() == "xml" and hasattr(value, "read"):
                return await value.read()
    raise HTTPException(400, "falta el archivo 'xml' (multipart/form-data)")


def _wants_xml(request: Request) -> bool:
    accept = request.headers.get("accept", "").lower()
    return "xml" in accept and "json" not in accept


@router.get("/ecf/{tenant_id}/fe/{service:path}", tags=["e-CF receiver (public)"])
def receiver_get(tenant_id: str, service: str, db: Db) -> Response:
    if service.lower().rstrip("/") != "autenticacion/api/semilla":
        raise HTTPException(404, "Not Found")
    return Response(receiver.new_seed(_company(db, tenant_id).id), media_type="application/xml")


@router.post("/ecf/{tenant_id}/fe/{service:path}", tags=["e-CF receiver (public)"])
async def receiver_post(tenant_id: str, service: str, request: Request, db: Db) -> Response:
    name = service.lower().rstrip("/")
    if name not in ("autenticacion/api/validacioncertificado", "recepcion/api/ecf", "aprobacioncomercial/api/ecf"):
        raise HTTPException(404, "Not Found")
    t = await run_in_threadpool(_company, db, tenant_id)
    if name == "autenticacion/api/validacioncertificado":
        token = await run_in_threadpool(receiver.exchange_seed, db, t, await _upload(request))
        if _wants_xml(request):
            body = "".join(f"<{k}>{escape(token[k])}</{k}>" for k in ("token", "expira", "expedido"))
            return Response(f"<RespuestaAutenticacion>{body}</RespuestaAutenticacion>", media_type="application/xml")
        return JSONResponse(token)
    receiver.check_token(t.id, request.headers.get("authorization"))
    data = await _upload(request)
    if name == "recepcion/api/ecf":
        return Response(await run_in_threadpool(receiver.receive, db, t, data), media_type="application/xml")
    await run_in_threadpool(receiver.receive_approval, db, t, data)
    text = ["Aprobación comercial recibida"]  # clients read either `mensaje` or `mensajes`
    return JSONResponse({"codigo": 1, "estado": text[0], "mensaje": text, "mensajes": text})


# ------------------------------------------------------------------------------------------------ staff
def _row(db, t: TenantRow, received_id: str) -> ReceivedEcfRow:
    r = db.get(ReceivedEcfRow, received_id)
    if r is None or r.tenant_id != t.id:
        raise HTTPException(404, "received e-CF not found")
    return r


@router.get("/v1/crm/received-ecf", tags=["received e-CF"])
def list_received(db: Db, t: Tenant, _: Reader, status: str | None = None, q: str = "",
                  limit: int = Query(100, le=1000), offset: int = 0) -> dict[str, Any]:
    stmt = select(ReceivedEcfRow).where(ReceivedEcfRow.tenant_id == t.id)
    if status:
        stmt = stmt.where(ReceivedEcfRow.status == status)
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(ReceivedEcfRow.issuer_name.ilike(like) | ReceivedEcfRow.encf.ilike(like)
                          | ReceivedEcfRow.issuer_rnc.ilike(like))
    rows = db.scalars(stmt.order_by(ReceivedEcfRow.received_at.desc(), ReceivedEcfRow.id).limit(limit).offset(offset))
    pending = db.scalar(select(func.count()).where(ReceivedEcfRow.tenant_id == t.id,
                                                   ReceivedEcfRow.status == "received"))
    return {"items": [S.received_ecf(r) for r in rows], "pending": pending}


@router.get("/v1/crm/received-ecf/{received_id}", tags=["received e-CF"])
def get_received(received_id: str, db: Db, t: Tenant, _: Reader) -> dict:
    return S.received_ecf(_row(db, t, received_id), full=True)


@router.post("/v1/crm/received-ecf/{received_id}/decision", tags=["received e-CF"])
def decide_received(received_id: str, body: S.ReceivedEcfDecisionIn, request: Request, db: Db, t: Tenant,
                    who: Bookkeeper) -> dict:
    """Commercial approval or rejection: signs the ACECF, sends it, and records approved purchases in the 606."""
    row = _row(db, t, received_id)
    choice = receiver.ExpenseChoice(body.expense_type, body.payment_form) if body.create_expense else None
    receiver.decide(db, request.app.state, t, row, approve=body.decision == "approve", reason=body.reason,
                    actor=who.name, expense=choice)
    record_audit(db, t.id, who.actor, f"ecf.{row.status}", "received_ecf", row.id,
                 {"encf": row.encf, "reason": row.reject_reason, "expense_id": row.expense_id})
    db.commit()
    return S.received_ecf(row)


@router.post("/v1/crm/received-ecf/{received_id}/resend", tags=["received e-CF"])
def resend_decision(received_id: str, request: Request, db: Db, t: Tenant, who: Bookkeeper) -> dict:
    """Send a decision again when DGII or the supplier could not be reached."""
    row = _row(db, t, received_id)
    if row.status == "received":
        raise HTTPException(409, "decide first: approve or reject")
    receiver.send_approval(db, request.app.state, t, row)
    record_audit(db, t.id, who.actor, "ecf.decision_resent", "received_ecf", row.id, {"error": row.delivery_error})
    db.commit()
    return S.received_ecf(row)


@router.get("/v1/crm/received-ecf-address", tags=["received e-CF"])
def receiver_address(request: Request, db: Db, t: Tenant, _: Reader) -> dict:
    """The base URL to register in DGII's directory, and whether this company is ready to receive."""
    c = fiscal.company(db, t)
    public = (get_settings().crm_public_url or str(request.base_url)).rstrip("/")
    problems = [p for p, bad in (("falta el RNC de la empresa", not c.rnc),
                                 ("falta el certificado digital (.p12)",
                                  not c.cert_p12_enc and c.dgii_environment != "simulator"),
                                 ("falta DGII_TRUSTED_CA_FILE (certificados INDOTEL)",
                                  c.dgii_environment == "ecf" and not receiver.trust.trusted_cas()),
                                 ("la dirección pública debe ser HTTPS", not public.startswith("https://"))) if bad]
    return {"base_url": f"{public}/ecf/{t.id}", "ready": not problems, "problems": problems}
