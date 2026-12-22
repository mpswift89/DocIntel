"""Customers (casillero holders): search, profile, create/edit, account statement."""

import re
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select

from .. import schemas as S
from ..db import ClientRow, PackageRow, SequenceRow, next_sequence, record_audit
from ..deps import Db, Principal, Tenant, require
from ..dgii.ecf_xml import valid_rnc
from ..fiscal import VALID_STATUSES
from ..lifecycle import DR_STATUSES
from ..models import BranchRow, FiscalDocumentRow, PaymentRow

router = APIRouter(prefix="/v1/crm/customers", tags=["customers"])
Reader = Annotated[Principal, Depends(require("customers.read"))]
Writer = Annotated[Principal, Depends(require("customers.write"))]


def get_customer(db, t, customer_id: str) -> ClientRow:
    c = db.get(ClientRow, customer_id)
    if c is None or c.tenant_id != t.id:
        raise HTTPException(404, "customer not found")
    return c


def next_casillero(db, t) -> str:
    """Next free casillero number for the tenant (prefix-NNNNN), continuing after the highest one in use."""
    highest = 10000
    if db.get(SequenceRow, (t.id, "casillero")) is None:
        for (cas,) in db.execute(select(ClientRow.casillero).where(ClientRow.tenant_id == t.id)):
            if m := re.fullmatch(rf"{re.escape(t.casillero_prefix)}-(\d+)", cas or ""):
                highest = max(highest, int(m.group(1)))
    return f"{t.casillero_prefix}-{next_sequence(db, t.id, 'casillero', start=highest):05d}"


def validate(body: S.CustomerIn) -> str:
    name = body.name.strip() or f"{body.first_name} {body.last_name}".strip()
    if not name:
        raise HTTPException(422, "a name is required")
    if body.doc_number:
        if body.doc_type == "cedula" and not re.fullmatch(r"\d{11}", body.doc_number):
            raise HTTPException(422, "cédula must be 11 digits")
        if body.doc_type == "rnc" and not valid_rnc(body.doc_number):
            raise HTTPException(422, "RNC must be 9 digits")
    if body.wants_fiscal_credit and not (valid_rnc(body.doc_number) and body.doc_type in ("rnc", "cedula")
                                         and (body.fiscal_name or name)):
        raise HTTPException(422, "crédito fiscal (E31) needs an RNC or cédula and a razón social")
    if body.email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", body.email):
        raise HTTPException(422, "email is not valid")
    return name


def stats(db, t, c: ClientRow) -> dict:
    by_status = dict(db.execute(select(PackageRow.status, func.count()).where(
        PackageRow.tenant_id == t.id, PackageRow.client_id == c.id).group_by(PackageRow.status)).all())
    docs = list(db.scalars(select(FiscalDocumentRow).where(
        FiscalDocumentRow.tenant_id == t.id, FiscalDocumentRow.customer_id == c.id,
        FiscalDocumentRow.ecf_type.in_((31, 32)), FiscalDocumentRow.status.in_(VALID_STATUSES))))
    balance = sum((d.total_dop - d.paid_dop - d.credited_dop for d in docs), start=0)
    in_miami = sum(n for s, n in by_status.items() if s not in DR_STATUSES)
    return {"packages_total": sum(by_status.values()), "packages_in_miami": in_miami,
            "packages_in_transit_or_dr": sum(n for s, n in by_status.items() if s in DR_STATUSES
                                             and s not in ("delivered", "returned")),
            "packages_by_status": by_status, "balance_dop": S.m(balance), "invoices": len(docs)}


@router.get("")
def search(db: Db, t: Tenant, _: Reader, q: str = "", status: str | None = None, branch_id: str | None = None,
           limit: int = Query(50, le=500), offset: int = 0) -> dict:
    stmt = select(ClientRow).where(ClientRow.tenant_id == t.id)
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(ClientRow.name.ilike(like), ClientRow.casillero.ilike(like),
                              ClientRow.email.ilike(like), ClientRow.phone.ilike(like), ClientRow.mobile.ilike(like),
                              ClientRow.doc_number.ilike(like), ClientRow.cedula.ilike(like),
                              ClientRow.fiscal_name.ilike(like)))
    if status:
        stmt = stmt.where(ClientRow.status == status)
    if branch_id:
        stmt = stmt.where(ClientRow.branch_id == branch_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(ClientRow.name).limit(limit).offset(offset))
    return {"items": [S.customer(c) for c in rows], "total": total}


@router.get("/{customer_id}")
def get(customer_id: str, db: Db, t: Tenant, _: Reader) -> dict:
    c = get_customer(db, t, customer_id)
    return S.customer(c, {"stats": stats(db, t, c)})


@router.post("", status_code=201)
def create(body: S.CustomerIn, db: Db, t: Tenant, who: Writer) -> dict:
    name = validate(body)
    if body.branch_id and db.get(BranchRow, body.branch_id) is None:
        raise HTTPException(422, "unknown branch")
    if body.doc_number and db.scalars(select(ClientRow).where(
            ClientRow.tenant_id == t.id, ClientRow.doc_number == body.doc_number)).first():
        raise HTTPException(409, "a customer with this document already exists")
    c = ClientRow(id=f"cl_{uuid.uuid4().hex[:12]}", tenant_id=t.id, casillero=next_casillero(db, t), name=name,
                  cedula=body.doc_number if body.doc_type == "cedula" else "",
                  **body.model_dump(exclude={"name"}))
    db.add(c)
    record_audit(db, t.id, who.actor, "customer.created", "customer", c.id, {"casillero": c.casillero})
    db.commit()
    return S.customer(c, {"stats": stats(db, t, c)})


@router.put("/{customer_id}")
def update(customer_id: str, body: S.CustomerIn, db: Db, t: Tenant, who: Writer) -> dict:
    c = get_customer(db, t, customer_id)
    name = validate(body)
    changed = {k: v for k, v in body.model_dump(exclude={"name"}).items() if getattr(c, k) != v}
    for k, v in body.model_dump(exclude={"name"}).items():
        setattr(c, k, v)
    c.name = name
    if body.doc_type == "cedula":
        c.cedula = body.doc_number
    record_audit(db, t.id, who.actor, "customer.updated", "customer", c.id, {"fields": sorted(changed)})
    db.commit()
    return S.customer(c, {"stats": stats(db, t, c)})


@router.get("/{customer_id}/statement")
def statement(customer_id: str, db: Db, t: Tenant, _: Reader) -> dict:
    """Account statement: invoices, credit notes and payments in date order with a running balance."""
    c = get_customer(db, t, customer_id)
    docs = list(db.scalars(select(FiscalDocumentRow).where(
        FiscalDocumentRow.tenant_id == t.id, FiscalDocumentRow.customer_id == c.id,
        FiscalDocumentRow.status.in_(VALID_STATUSES))))
    pays = list(db.scalars(select(PaymentRow).where(PaymentRow.tenant_id == t.id, PaymentRow.customer_id == c.id,
                                                    PaymentRow.voided.is_(False))))
    entries = [(d.issue_date, 0, d.number, d.encf, "credit_note" if d.ecf_type == 34 else "invoice",
                -d.total_dop if d.ecf_type == 34 else d.total_dop) for d in docs]
    entries += [(p.paid_on, 1, p.reference or p.method, "", "payment", -p.amount_dop) for p in pays]
    running, out = 0, []
    for day, _, ref, encf, kind, amount in sorted(entries, key=lambda e: (e[0], e[1])):
        running += amount
        out.append({"date": day.isoformat(), "kind": kind, "reference": ref, "encf": encf,
                    "amount_dop": S.m(amount), "balance_dop": S.m(running)})
    return {"customer": S.customer(c), "entries": out, "balance_dop": S.m(running)}
