"""The receiving side of electronic invoicing: suppliers' e-CF arrive here, and so do customers' commercial approvals.

Every electronic issuer must also be a receiver (Ley 32-23). DGII publishes the company's base URL in its directory,
and other issuers call the four `/fe/...` services below it (routers/receiver.py).

    supplier → POST e-CF → checks → signed ARECF (0 received, or 1 with a reason)
    staff → approve / reject → signed ACECF → to DGII and to the supplier; approved ones can become a 606 expense
    customer → POST ACECF about an invoice we issued → stored and shown on that invoice

Authentication is stateless, so any replica can answer: the seed carries its own HMAC and the bearer token is encrypted
with CRM_DATA_KEY. A used seed is burned in the database.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from lxml import etree
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import fiscal, trust, vault
from .db import IdempotencyRow, TenantRow, now, record_audit
from .dgii import b2b_xml as B
from .dgii import ecf_xml as X
from .dgii import schemas
from .dgii.gateway import DgiiError
from .dgii.signing import Signer, SigningError, verify
from .models import (
    CommercialApprovalRow,
    CompanyRow,
    ExpenseRow,
    FiscalDocumentRow,
    ReceivedEcfRow,
    SupplierRow,
)

SEED_TTL_S = 300
TOKEN_TTL_S = 3600


def _ast(t: datetime) -> datetime:
    """Dominican time (UTC-4, no daylight saving): what the dates inside DGII documents mean."""
    return t - timedelta(hours=4)


# ---------------------------------------------------------------------------------------------- authentication
def _seed_mac(tenant_id: str, ts: str, nonce: str) -> str:
    key = vault.derived_key("ecf-receiver-seed")
    return hmac.new(key, f"{tenant_id}.{ts}.{nonce}".encode(), hashlib.sha256).hexdigest()[:40]


def new_seed(tenant_id: str) -> bytes:
    ts, nonce = str(int(time.time())), secrets.token_hex(16)
    value = base64.b64encode(f"{ts}.{nonce}.{_seed_mac(tenant_id, ts, nonce)}".encode()).decode()
    return (f'<?xml version="1.0" encoding="utf-8"?><SemillaModel><valor>{value}</valor>'
            f"<fecha>{datetime.now(UTC).isoformat()}</fecha></SemillaModel>").encode()


def exchange_seed(db: Session, tenant: TenantRow, signed: bytes) -> dict[str, str]:
    c = fiscal.company(db, tenant)
    try:
        root = B.safe_parse(signed)
        ts, nonce, mac = base64.b64decode(root.findtext("valor") or "", validate=True).decode().split(".")
    except (B.BadXml, ValueError) as exc:
        raise HTTPException(400, f"semilla no válida: {exc}") from None
    if not hmac.compare_digest(mac, _seed_mac(tenant.id, ts, nonce)) or time.time() - int(ts) > SEED_TTL_S:
        raise HTTPException(401, "semilla desconocida o vencida")
    ok, why, cert = verify(signed)
    trusted, note = trust.check(cert, c.dgii_environment) if ok else (False, why)
    if not trusted:
        raise HTTPException(401, f"certificado no válido: {note}")
    db.add(IdempotencyRow(tenant_id=tenant.id, key=f"ecf-seed:{nonce}", request_hash=mac, status_code=200, response={}))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(401, "semilla ya utilizada") from None
    issued = datetime.now(UTC)
    token = vault.encrypt(json.dumps({"use": "ecf-receiver", "tenant": tenant.id,
                                      "sub": cert.subject.rfc4514_string()}).encode())
    z = lambda t: t.isoformat(timespec="seconds").replace("+00:00", "Z")  # noqa: E731
    return {"token": token, "expira": z(issued + timedelta(seconds=TOKEN_TTL_S)), "expedido": z(issued)}


def check_token(tenant_id: str, authorization: str | None) -> str:
    """The certificate subject the caller proved, or 401."""
    scheme, _, token = (authorization or "").partition(" ")
    try:
        claims = json.loads(vault.decrypt(token.strip(), ttl=TOKEN_TTL_S)) if scheme.lower() == "bearer" else {}
    except (vault.VaultError, InvalidToken, ValueError):
        claims = {}
    if claims.get("use") != "ecf-receiver" or claims.get("tenant") != tenant_id:
        raise HTTPException(401, "token inválido o expirado")
    return claims["sub"]


# ---------------------------------------------------------------------------------------------- reception
def _signer(c: CompanyRow) -> Signer:
    """Fail closed: without the company's own certificate no acknowledgment can be signed."""
    try:
        return fiscal.signer_for(c)
    except HTTPException as exc:
        raise HTTPException(503, f"receptor no disponible: {exc.detail}") from None


def receive(db: Session, tenant: TenantRow, xml: bytes) -> bytes:
    """Check a supplier's e-CF, keep it, and return our signed ARECF."""
    c = fiscal.company(db, tenant)
    if not X.valid_rnc(c.rnc):
        raise HTTPException(503, "receptor no disponible: falta el RNC de la empresa")
    signer = _signer(c)
    try:
        root = B.safe_parse(xml)
    except B.BadXml as exc:
        raise HTTPException(400, str(exc)) from None
    issuer_rnc = (root.findtext("Encabezado/Emisor/RNCEmisor") or "").strip()
    encf = (root.findtext("Encabezado/IdDoc/eNCF") or "").strip()
    if root.tag != "ECF" or not X.valid_rnc(issuer_rnc) or not X.valid_encf(encf):
        raise HTTPException(400, "se esperaba un ECF con RNCEmisor y eNCF")  # nothing an ARECF could refer to

    ok, why, cert = verify(xml)
    trusted, note = trust.check(cert, c.dgii_environment) if ok else (False, why)
    problems = schemas.errors(root)
    doc: B.IncomingEcf | None = None
    if not problems:
        try:
            doc = B.read_ecf(root)
        except B.BadXml as exc:
            problems = [str(exc)]
    motivo: int | None = None
    if problems:
        motivo, detail = B.SPEC_ERROR, problems[0]
    elif not (ok and trusted):
        motivo, detail = B.SIGNATURE_ERROR, note
    elif doc.buyer_rnc != c.rnc:
        motivo, detail = B.WRONG_BUYER, f"RNCComprador {doc.buyer_rnc or '(vacío)'}"
    else:
        detail = note

    at = now().replace(microsecond=0)
    if motivo is None:
        row = ReceivedEcfRow(
            id=f"rcv_{uuid.uuid4().hex[:12]}", tenant_id=tenant.id, issuer_rnc=doc.issuer_rnc,
            issuer_name=doc.issuer_name[:150], ecf_type=doc.ecf_type, encf=doc.encf, ncf_modified=doc.ncf_modified,
            issue_date=doc.issue_date, services_dop=doc.services, goods_dop=doc.goods, itbis_dop=doc.itbis,
            isc_dop=doc.isc, total_dop=doc.total, lines=doc.lines, xml=xml.decode("utf-8-sig"),
            signer_subject=cert.subject.rfc4514_string()[:300], trust_note=note[:200],
            dgii_environment=c.dgii_environment, received_at=at)
        db.add(row)
        try:
            db.flush()  # the unique (tenant, issuer, e-NCF) key decides duplicates, even between two servers
        except IntegrityError:
            db.rollback()
            c = fiscal.company(db, tenant)
            motivo, detail, row = B.DUPLICATE, "ya recibido", None
    else:
        row = None
    arecf = signer.sign(B.build_arecf(issuer_rnc, c.rnc, encf, _ast(at), motivo)).xml
    if row is not None:
        row.arecf_xml = arecf.decode()
    record_audit(db, tenant.id, f"issuer:{issuer_rnc}", "ecf.received" if motivo is None else "ecf.refused",
                 "received_ecf", row.id if row else encf,
                 {"encf": encf, "motivo": motivo, "detail": str(detail)[:300]})
    db.commit()
    return arecf


def receive_approval(db: Session, tenant: TenantRow, xml: bytes) -> None:
    """A customer's ACECF about an e-CF this company issued."""
    c = fiscal.company(db, tenant)
    try:
        root = B.safe_parse(xml)
        problems = schemas.errors(root) if root.tag == "ACECF" else ["se esperaba un ACECF"]
        if problems:
            raise B.BadXml(problems[0])
        a = B.read_acecf(root)
    except B.BadXml as exc:
        raise HTTPException(400, str(exc)) from None
    ok, why, cert = verify(xml)
    trusted, note = trust.check(cert, c.dgii_environment) if ok else (False, why)
    if not trusted:
        raise HTTPException(400, f"firma no válida: {note}")
    doc = db.scalars(select(FiscalDocumentRow).where(FiscalDocumentRow.tenant_id == tenant.id,
                                                     FiscalDocumentRow.encf == a.encf)).first()
    if a.issuer_rnc != c.rnc or doc is None or doc.buyer_doc != a.buyer_rnc or doc.total_dop != a.total:
        raise HTTPException(400, "la aprobación no corresponde a un e-CF emitido por esta empresa")
    row = db.scalars(select(CommercialApprovalRow).where(CommercialApprovalRow.document_id == doc.id)).first()
    if row is None:
        row = CommercialApprovalRow(id=f"apc_{uuid.uuid4().hex[:12]}", tenant_id=tenant.id, document_id=doc.id)
        db.add(row)
    elif row.approved != a.approved:
        raise HTTPException(400, "este e-CF ya tiene una aprobación comercial distinta")
    row.buyer_rnc, row.approved, row.reason, row.xml = a.buyer_rnc, a.approved, a.reason, xml.decode("utf-8-sig")
    record_audit(db, tenant.id, f"buyer:{a.buyer_rnc}", "ecf.commercial_approval", "invoice", doc.id,
                 {"encf": a.encf, "approved": a.approved, "reason": a.reason})
    db.commit()


# ---------------------------------------------------------------------------------------------- staff decision
@dataclass(frozen=True)
class ExpenseChoice:
    expense_type: str = "02"
    payment_form: str = "04"


def decide(db: Session, app_state: Any, tenant: TenantRow, row: ReceivedEcfRow, *, approve: bool, reason: str,
           actor: str, expense: ExpenseChoice | None) -> ReceivedEcfRow:
    if row.status != "received":
        raise HTTPException(409, f"{row.encf} was already {row.status}")
    if not approve and not reason.strip():
        raise HTTPException(422, "a rejection needs a reason: the supplier receives it")
    c = fiscal.company(db, tenant)
    try:
        signed = fiscal.signer_for(c).sign(B.build_acecf(row.issuer_rnc, row.encf, row.issue_date, row.total_dop,
                                                         c.rnc, _ast(now()), approve=approve, reason=reason))
    except SigningError as exc:
        raise HTTPException(409, str(exc)) from None
    row.acecf_xml = signed.xml.decode()
    row.status, row.reject_reason = ("approved" if approve else "rejected"), reason.strip()[:250]
    row.decided_by, row.decided_at = actor, now()
    if approve and expense:
        row.expense_id = _to_expense(db, tenant, row, expense, actor)
    db.flush()
    return send_approval(db, app_state, tenant, row)


def send_approval(db: Session, app_state: Any, tenant: TenantRow, row: ReceivedEcfRow) -> ReceivedEcfRow:
    """Deliver the ACECF to DGII and to the supplier. Whatever fails stays pending and can be sent again."""
    c = fiscal.company(db, tenant)
    gw = fiscal.gateway_for(app_state, c, fiscal.signer_for(c))
    name, problems = X.file_name(row.issuer_rnc, row.encf), []
    if not row.acecf_sent_dgii:
        try:
            r = gw.send_acecf(name, row.acecf_xml.encode())
            row.acecf_sent_dgii = str(r.get("codigo")) in ("1", "01")
            if not row.acecf_sent_dgii:
                problems.append(f"DGII: {r.get('estado') or ''} {r.get('mensaje') or ''}".strip())
        except DgiiError as exc:
            problems.append(f"DGII: {exc}")
    if not row.acecf_sent_issuer:
        try:
            gw.send_acecf_to_issuer(row.issuer_rnc, name, row.acecf_xml.encode())
            row.acecf_sent_issuer = True
        except DgiiError as exc:
            problems.append(f"suplidor: {exc}")
    row.delivery_error = "; ".join(problems)[:300]
    return row


def _to_expense(db: Session, tenant: TenantRow, row: ReceivedEcfRow, choice: ExpenseChoice, actor: str) -> str:
    """The approved e-CF becomes a purchase in the 606. The supplier is created on its first invoice."""
    s = db.scalars(select(SupplierRow).where(SupplierRow.tenant_id == tenant.id,
                                             SupplierRow.rnc == row.issuer_rnc)).first()
    if s is None:
        name = row.issuer_name or row.issuer_rnc
        if db.scalars(select(SupplierRow).where(SupplierRow.tenant_id == tenant.id, SupplierRow.name == name)).first():
            name = f"{name} ({row.issuer_rnc})"
        s = SupplierRow(id=f"sup_{uuid.uuid4().hex[:10]}", tenant_id=tenant.id, name=name, kind="vendor", country="DO",
                        rnc=row.issuer_rnc, doc_type="cedula" if len(row.issuer_rnc) == 11 else "rnc",
                        default_expense_type=choice.expense_type)
        db.add(s)
        db.flush()
    existing = db.scalars(select(ExpenseRow).where(ExpenseRow.tenant_id == tenant.id, ExpenseRow.supplier_id == s.id,
                                                   ExpenseRow.ncf == row.encf)).first()
    if existing:  # someone already typed it in by hand
        return existing.id
    e = ExpenseRow(id=f"exp_{uuid.uuid4().hex[:12]}", tenant_id=tenant.id, supplier_id=s.id, ncf=row.encf,
                   ncf_modified=row.ncf_modified, issued_on=row.issue_date, expense_type=choice.expense_type,
                   services_dop=row.services_dop, goods_dop=row.goods_dop, itbis_dop=row.itbis_dop, isc_dop=row.isc_dop,
                   payment_form=choice.payment_form, description=f"e-CF recibido {row.encf}", created_by=actor)
    db.add(e)
    return e.id


def deliver_to_buyer(db: Session, app_state: Any, tenant: TenantRow, doc: FiscalDocumentRow) -> FiscalDocumentRow:
    """Send an accepted e-CF to the customer's own receiver and keep their signed acknowledgment."""
    if doc.status not in fiscal.VALID_STATUSES:
        raise HTTPException(409, "only an e-CF accepted by DGII can be delivered to the customer")
    if len(doc.buyer_doc) != 9:
        raise HTTPException(409, "only companies (RNC) receive e-CF electronically")
    c = fiscal.company(db, tenant)
    gw = fiscal.gateway_for(app_state, c, fiscal.signer_for(c))
    try:
        answer = gw.send_ecf_to_buyer(doc.buyer_doc, X.file_name(c.rnc, doc.encf), doc.signed_xml.encode())
        root = B.safe_parse(answer)
    except (DgiiError, B.BadXml) as exc:
        raise HTTPException(502, f"customer's receiver: {exc}") from None
    ok, why, _ = verify(answer)
    if root.tag != "ARECF" or not ok or (root.findtext("DetalleAcusedeRecibo/eNCF") or "") != doc.encf:
        raise HTTPException(502, f"customer's receiver answered something that is not our ARECF ({why})")
    motivo = root.findtext("DetalleAcusedeRecibo/CodigoMotivoNoRecibido")
    doc.buyer_receipt = "received" if motivo is None else f"refused: {B.MOTIVOS.get(int(motivo), motivo)}"
    doc.buyer_arecf_xml = etree.tostring(root, encoding="unicode")
    return doc
