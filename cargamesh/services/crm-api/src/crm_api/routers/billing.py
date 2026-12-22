"""Invoices (DGII e-CF), payments, suppliers, expenses (606) and accounting reports (606/607/608, IT-1 worksheet)."""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import func, or_, select

from .. import accounting, fiscal, printing, receiver
from .. import schemas as S
from ..db import ClientRow, PackageRow, record_audit
from ..deps import Db, Principal, Tenant, Who, require
from ..dgii.ecf_xml import money
from ..models import CommercialApprovalRow, ExpenseRow, FiscalDocumentRow, PaymentRow, SupplierRow
from .customers import get_customer

router = APIRouter(prefix="/v1/crm")
Reader = Annotated[Principal, Depends(require("invoices.read"))]
Issuer = Annotated[Principal, Depends(require("invoices.issue"))]
Voider = Annotated[Principal, Depends(require("invoices.void"))]
Cashier = Annotated[Principal, Depends(require("payments.write"))]
Bookkeeper = Annotated[Principal, Depends(require("expenses.write"))]
Reports = Annotated[Principal, Depends(require("reports.read"))]


def get_doc(db, t, document_id: str) -> FiscalDocumentRow:
    d = db.get(FiscalDocumentRow, document_id)
    if d is None or d.tenant_id != t.id:
        raise HTTPException(404, "invoice not found")
    return d


def full(db, d: FiscalDocumentRow) -> dict:
    pays = list(db.scalars(select(PaymentRow).where(PaymentRow.document_id == d.id).order_by(PaymentRow.paid_on)))
    pkgs = list(db.scalars(select(PackageRow.id, ).where(PackageRow.fiscal_document_id == d.id)))
    out = S.document(d, lines=fiscal.doc_lines(db, d), payments=pays)
    out["package_ids"] = pkgs
    if d.ecf_type != 34:
        notes = db.scalars(select(FiscalDocumentRow).where(FiscalDocumentRow.ref_document_id == d.id))
        out["credit_notes"] = [S.document(n) for n in notes]
    a = db.scalars(select(CommercialApprovalRow).where(CommercialApprovalRow.document_id == d.id)).first()
    out["commercial_approval"] = {"approved": a.approved, "reason": a.reason, "received_at": S.ts(a.received_at)
                                  } if a else None
    return out


# ------------------------------------------------------------------------------------------------ invoices
@router.get("/invoices", tags=["invoices"])
def list_invoices(db: Db, t: Tenant, _: Reader, status: str | None = None, ecf_type: int | None = None,
                  customer_id: str | None = None, q: str = "", date_from: date | None = None,
                  date_to: date | None = None, unpaid: bool = False, limit: int = Query(100, le=1000),
                  offset: int = 0) -> dict:
    stmt = select(FiscalDocumentRow).where(FiscalDocumentRow.tenant_id == t.id)
    if status:
        stmt = stmt.where(FiscalDocumentRow.status.in_(status.split(",")))
    if ecf_type:
        stmt = stmt.where(FiscalDocumentRow.ecf_type == ecf_type)
    if customer_id:
        stmt = stmt.where(FiscalDocumentRow.customer_id == customer_id)
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(FiscalDocumentRow.number.ilike(like), FiscalDocumentRow.encf.ilike(like),
                              FiscalDocumentRow.buyer_name.ilike(like), FiscalDocumentRow.buyer_doc.ilike(like)))
    if date_from:
        stmt = stmt.where(FiscalDocumentRow.issue_date >= date_from)
    if date_to:
        stmt = stmt.where(FiscalDocumentRow.issue_date <= date_to)
    if unpaid:
        stmt = stmt.where(FiscalDocumentRow.ecf_type != 34, FiscalDocumentRow.status.in_(fiscal.VALID_STATUSES),
                          FiscalDocumentRow.total_dop > FiscalDocumentRow.paid_dop + FiscalDocumentRow.credited_dop)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(FiscalDocumentRow.created_at.desc()).limit(limit).offset(offset))
    return {"items": [S.document(d) for d in rows], "total": total}


@router.post("/invoices", status_code=201, tags=["invoices"])
def create_invoice(body: S.InvoiceIn, request: Request, db: Db, t: Tenant, who: Issuer) -> dict:
    customer = get_customer(db, t, body.customer_id)
    if customer.status != "active":
        raise HTTPException(409, f"customer is {customer.status}")
    if not body.package_ids and not body.extra_lines:
        raise HTTPException(422, "choose packages or add lines")
    doc = fiscal.create_draft(db, t, customer, body.package_ids, actor=who.name, ecf_type=body.ecf_type,
                              payment_type=body.payment_type, due_date=body.due_date, extra_lines=body.extra_lines,
                              notes=body.notes, issue_date=body.issue_date)
    record_audit(db, t.id, who.actor, "invoice.drafted", "invoice", doc.id,
                 {"number": doc.number, "type": doc.ecf_type, "total_dop": str(doc.total_dop)})
    db.commit()
    if body.issue_now:
        return issue_invoice(doc.id, request, db, t, who)
    return full(db, doc)


@router.get("/invoices/{document_id}", tags=["invoices"])
def get_invoice(document_id: str, db: Db, t: Tenant, _: Reader) -> dict:
    return full(db, get_doc(db, t, document_id))


@router.post("/invoices/{document_id}/issue", tags=["invoices"])
def issue_invoice(document_id: str, request: Request, db: Db, t: Tenant, who: Issuer) -> dict:
    d = get_doc(db, t, document_id)
    try:
        fiscal.issue(db, request.app.state, t, d)
    except HTTPException:
        db.rollback()  # e.g. no e-NCF range: nothing consumed
        raise
    record_audit(db, t.id, who.actor, "invoice.issued", "invoice", d.id,
                 {"encf": d.encf, "status": d.status, "track_id": d.track_id, "route": d.dgii_route})
    db.commit()
    return full(db, d)


@router.post("/invoices/{document_id}/submit", tags=["invoices"])
def resubmit(document_id: str, request: Request, db: Db, t: Tenant, who: Issuer) -> dict:
    """Retry sending a signed invoice (DGII was unreachable when it was issued)."""
    d = get_doc(db, t, document_id)
    if d.status != "signed":
        raise HTTPException(409, f"only signed, unsent invoices can be resubmitted (status={d.status})")
    fiscal.submit(db, request.app.state, t, d)
    record_audit(db, t.id, who.actor, "invoice.submitted", "invoice", d.id, {"status": d.status})
    db.commit()
    return full(db, d)


@router.post("/invoices/{document_id}/refresh", tags=["invoices"])
def refresh(document_id: str, request: Request, db: Db, t: Tenant, _: Reader) -> dict:
    d = get_doc(db, t, document_id)
    fiscal.refresh(db, request.app.state, t, d)
    db.commit()
    return full(db, d)


@router.post("/invoices/refresh-pending", tags=["invoices"])
def refresh_pending(request: Request, db: Db, t: Tenant, _: Reader) -> dict:
    """Poll DGII for every sent invoice and retry signed ones (the app calls this periodically)."""
    out = {"checked": 0, "resubmitted": 0, "changed": 0}
    for d in list(db.scalars(select(FiscalDocumentRow).where(FiscalDocumentRow.tenant_id == t.id,
                                                             FiscalDocumentRow.status.in_(("sent", "signed")))
                             .limit(200))):
        before = d.status
        if d.status == "sent":
            fiscal.refresh(db, request.app.state, t, d)
            out["checked"] += 1
        else:
            fiscal.submit(db, request.app.state, t, d)
            out["resubmitted"] += 1
        out["changed"] += d.status != before
    db.commit()
    return out


@router.post("/invoices/{document_id}/credit-note", status_code=201, tags=["invoices"])
def create_credit_note(document_id: str, body: S.CreditNoteIn, request: Request, db: Db, t: Tenant,
                       who: Voider) -> dict:
    original = get_doc(db, t, document_id)
    note = fiscal.credit_note(db, t, original, actor=who.name, reason=body.reason, code=body.code,
                              amount_dop=body.amount_dop)
    record_audit(db, t.id, who.actor, "credit_note.drafted", "invoice", note.id,
                 {"original": original.encf, "amount_dop": str(note.total_dop)})
    db.commit()
    return issue_invoice(note.id, request, db, t, who)


@router.post("/invoices/{document_id}/deliver", tags=["invoices"])
def deliver_invoice(document_id: str, request: Request, db: Db, t: Tenant, who: Issuer) -> dict:
    """Send an accepted e-CF to the customer company's own receiver (address from DGII's directory)."""
    d = receiver.deliver_to_buyer(db, request.app.state, t, get_doc(db, t, document_id))
    record_audit(db, t.id, who.actor, "invoice.delivered", "invoice", d.id, {"receipt": d.buyer_receipt})
    db.commit()
    return full(db, d)


@router.post("/invoices/{document_id}/void", tags=["invoices"])
def void_invoice(document_id: str, body: S.VoidIn, db: Db, t: Tenant, who: Voider) -> dict:
    d = get_doc(db, t, document_id)
    fiscal.void(db, t, d, actor=who.name, void_type=body.void_type, reason=body.reason)
    record_audit(db, t.id, who.actor, "invoice.voided", "invoice", d.id, {"encf": d.encf, "reason": body.reason})
    db.commit()
    return full(db, d)


@router.get("/invoices/{document_id}/pdf", tags=["invoices"])
def invoice_pdf(document_id: str, db: Db, t: Tenant, _: Reader) -> Response:
    d = get_doc(db, t, document_id)
    customer = db.get(ClientRow, d.customer_id) if d.customer_id else None
    lines = fiscal.doc_lines(db, d)
    ids = {ln.package_id for ln in lines if ln.package_id}
    packages = {p.id: p for p in db.scalars(select(PackageRow).where(PackageRow.id.in_(ids)))} if ids else {}
    pdf = printing.invoice_pdf(d, lines, fiscal.company(db, t), customer.casillero if customer else "", packages)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{d.encf or d.number}.pdf"'})


@router.get("/invoices/{document_id}/xml", tags=["invoices"])
def invoice_xml(document_id: str, db: Db, t: Tenant, _: Reader) -> Response:
    d = get_doc(db, t, document_id)
    if not d.signed_xml:
        raise HTTPException(404, "the invoice has not been signed yet")
    c = fiscal.company(db, t)
    return Response(d.signed_xml, media_type="application/xml",
                    headers={"Content-Disposition": f'attachment; filename="{c.rnc}{d.encf}.xml"'})


# ------------------------------------------------------------------------------------------------ payments
@router.post("/payments", status_code=201, tags=["payments"])
def add_payment(body: S.PaymentIn, db: Db, t: Tenant, who: Cashier) -> dict:
    d = get_doc(db, t, body.document_id)
    if d.ecf_type == 34 or d.status not in fiscal.PAYABLE_STATUSES:
        raise HTTPException(409, "payments apply to issued invoices (not drafts, rejected, voided or credit notes)")
    amount = money(body.amount_dop)
    if amount > fiscal.balance(d):
        raise HTTPException(422, f"payment exceeds the balance ({fiscal.balance(d)})")
    p = PaymentRow(id=f"pay_{uuid.uuid4().hex[:12]}", tenant_id=t.id, document_id=d.id, customer_id=d.customer_id,
                   paid_on=body.paid_on or date.today(), method=body.method, amount_dop=amount,
                   reference=body.reference, received_by=who.name)
    db.add(p)
    d.paid_dop = money(d.paid_dop + amount)
    record_audit(db, t.id, who.actor, "payment.received", "payment", p.id,
                 {"invoice": d.number, "amount_dop": str(amount), "method": body.method})
    db.commit()
    return full(db, d)


@router.post("/payments/{payment_id}/void", tags=["payments"])
def void_payment(payment_id: str, db: Db, t: Tenant, who: Voider) -> dict:
    p = db.get(PaymentRow, payment_id)
    if p is None or p.tenant_id != t.id:
        raise HTTPException(404, "payment not found")
    if not p.voided:
        p.voided = True
        d = db.get(FiscalDocumentRow, p.document_id)
        d.paid_dop = money(d.paid_dop - p.amount_dop)
        record_audit(db, t.id, who.actor, "payment.voided", "payment", p.id, {"amount_dop": str(p.amount_dop)})
        db.commit()
    return full(db, db.get(FiscalDocumentRow, p.document_id))


@router.get("/payments", tags=["payments"])
def list_payments(db: Db, t: Tenant, _: Reader, date_from: date | None = None, date_to: date | None = None,
                  limit: int = Query(200, le=2000)) -> dict:
    stmt = select(PaymentRow).where(PaymentRow.tenant_id == t.id)
    if date_from:
        stmt = stmt.where(PaymentRow.paid_on >= date_from)
    if date_to:
        stmt = stmt.where(PaymentRow.paid_on <= date_to)
    return {"items": [S.payment(p) for p in db.scalars(stmt.order_by(PaymentRow.paid_on.desc()).limit(limit))]}


# ------------------------------------------------------------------------------------------------ suppliers
@router.get("/suppliers", tags=["suppliers"])
def list_suppliers(db: Db, t: Tenant, kind: str | None = None, q: str = "") -> dict:
    stmt = select(SupplierRow).where(SupplierRow.tenant_id == t.id)
    if kind:
        stmt = stmt.where(SupplierRow.kind.in_(kind.split(",")))
    if q:
        stmt = stmt.where(or_(SupplierRow.name.ilike(f"%{q}%"), SupplierRow.rnc.ilike(f"%{q}%")))
    return {"items": [S.supplier(s) for s in db.scalars(stmt.order_by(SupplierRow.name))]}


@router.post("/suppliers", status_code=201, tags=["suppliers"])
def create_supplier(body: S.SupplierIn, db: Db, t: Tenant, who: Who) -> dict:
    if not (who.can("expenses.write") or who.can("packages.write")):  # accounting adds vendors, Miami adds stores
        raise HTTPException(403, "missing permission expenses.write or packages.write")
    if db.scalars(select(SupplierRow).where(SupplierRow.tenant_id == t.id, SupplierRow.name == body.name)).first():
        raise HTTPException(409, "a supplier with this name exists")
    s = SupplierRow(id=f"sup_{uuid.uuid4().hex[:10]}", tenant_id=t.id, **body.model_dump())
    db.add(s)
    record_audit(db, t.id, who.actor, "supplier.created", "supplier", s.id, {"name": s.name})
    db.commit()
    return S.supplier(s)


@router.put("/suppliers/{supplier_id}", tags=["suppliers"])
def update_supplier(supplier_id: str, body: S.SupplierIn, db: Db, t: Tenant, who: Bookkeeper) -> dict:
    s = db.get(SupplierRow, supplier_id)
    if s is None or s.tenant_id != t.id:
        raise HTTPException(404, "supplier not found")
    for k, v in body.model_dump().items():
        setattr(s, k, v)
    db.commit()
    return S.supplier(s)


# ------------------------------------------------------------------------------------------------ expenses
@router.get("/expenses", tags=["expenses"])
def list_expenses(db: Db, t: Tenant, _: Reports, period: str | None = None, limit: int = Query(500, le=5000)
                  ) -> dict:
    stmt = (select(ExpenseRow, SupplierRow.name).join(SupplierRow, SupplierRow.id == ExpenseRow.supplier_id)
            .where(ExpenseRow.tenant_id == t.id))
    if period:
        start, end = accounting.period_bounds(period)
        stmt = stmt.where(ExpenseRow.issued_on.between(start, end))
    rows = db.execute(stmt.order_by(ExpenseRow.issued_on.desc()).limit(limit))
    return {"items": [S.expense(e, name) for e, name in rows]}


@router.post("/expenses", status_code=201, tags=["expenses"])
def create_expense(body: S.ExpenseIn, db: Db, t: Tenant, who: Bookkeeper) -> dict:
    s = db.get(SupplierRow, body.supplier_id)
    if s is None or s.tenant_id != t.id:
        raise HTTPException(404, "supplier not found")
    if not s.rnc:
        raise HTTPException(422, "the supplier needs an RNC/cédula to be reported in the 606")
    if body.services_dop + body.goods_dop <= 0:
        raise HTTPException(422, "services + goods must be positive")
    if body.itbis_to_cost_dop > body.itbis_dop:
        raise HTTPException(422, "ITBIS llevado al costo cannot exceed ITBIS facturado")
    if db.scalars(select(ExpenseRow).where(ExpenseRow.tenant_id == t.id, ExpenseRow.supplier_id == s.id,
                                           ExpenseRow.ncf == body.ncf.upper())).first():
        raise HTTPException(409, "this supplier NCF is already recorded")
    e = ExpenseRow(id=f"exp_{uuid.uuid4().hex[:12]}", tenant_id=t.id, created_by=who.name,
                   **{**body.model_dump(), "ncf": body.ncf.upper()})
    db.add(e)
    record_audit(db, t.id, who.actor, "expense.created", "expense", e.id, {"ncf": e.ncf, "supplier": s.name})
    db.commit()
    return S.expense(e, s.name)


@router.delete("/expenses/{expense_id}", tags=["expenses"])
def delete_expense(expense_id: str, db: Db, t: Tenant, who: Bookkeeper) -> dict:
    e = db.get(ExpenseRow, expense_id)
    if e is None or e.tenant_id != t.id:
        raise HTTPException(404, "expense not found")
    db.delete(e)
    record_audit(db, t.id, who.actor, "expense.deleted", "expense", expense_id, {"ncf": e.ncf})
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------------------------------------ reports
def _txt(report: accounting.TxtReport, fmt: str):
    if fmt == "txt":
        return Response(report.text().encode("utf-8"), media_type="text/plain",
                        headers={"Content-Disposition": f'attachment; filename="{report.file_name}"'})
    return {"code": report.code, "period": report.period, "rnc": report.rnc, "count": len(report.rows),
            "rows": report.rows, "warnings": report.warnings, "summary": report.summary,
            "file_name": report.file_name}


@router.get("/reports/607", tags=["reports"])
def r607(db: Db, t: Tenant, _: Reports, period: str, format: str = "json"):
    return _txt(accounting.report_607(db, t.id, period), format)


@router.get("/reports/606", tags=["reports"])
def r606(db: Db, t: Tenant, _: Reports, period: str, format: str = "json"):
    return _txt(accounting.report_606(db, t.id, period), format)


@router.get("/reports/608", tags=["reports"])
def r608(db: Db, t: Tenant, _: Reports, period: str, format: str = "json"):
    return _txt(accounting.report_608(db, t.id, period), format)


@router.get("/reports/itbis", tags=["reports"])
def itbis(db: Db, t: Tenant, _: Reports, period: str) -> dict:
    return accounting.itbis_summary(db, t.id, period)


@router.get("/reports/sales-book", tags=["reports"])
def sales_book(db: Db, t: Tenant, _: Reports, date_from: date, date_to: date) -> dict:
    return {"items": accounting.sales_book(db, t.id, date_from, date_to),
            "revenue_by_kind": accounting.revenue_by_kind(db, t.id, date_from, date_to),
            "collections": accounting.collections(db, t.id, date_from, date_to)}


@router.get("/reports/aging", tags=["reports"])
def aging(db: Db, t: Tenant, _: Reports, as_of: date | None = None) -> dict:
    return accounting.ar_aging(db, t.id, as_of or date.today())
