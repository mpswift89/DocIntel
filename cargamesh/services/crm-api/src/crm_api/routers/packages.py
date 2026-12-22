"""Packages and manifests: Miami receiving → charge sheet → flight manifest → DR customs → branch → delivery."""

import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from cargamesh_common.carriers import detect_carrier, normalize_tracking
from cargamesh_common.domain import ClassifiedItem, HoldReason
from cargamesh_common.domain import PackageStatus as PS
from cargamesh_common.pricing import billable_weight, quote_billing, quote_duties
from cargamesh_common.rules import load_rate_cards, load_tariff_rules
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import func, or_, select

from .. import printing
from .. import schemas as S
from ..db import (
    BillingInvoiceRow,
    ClientRow,
    NoteRow,
    PackageRow,
    RateCardRow,
    next_sequence,
    now,
    record_audit,
)
from ..deps import Db, Principal, Tenant, require
from ..fiscal import PAYABLE_STATUSES, balance
from ..lifecycle import transition
from ..models import BranchRow, FiscalDocumentRow, ManifestRow, SupplierRow, TrackingEventRow
from . import ai

router = APIRouter(prefix="/v1/crm", tags=["packages"])
Reader = Annotated[Principal, Depends(require("packages.read"))]
Writer = Annotated[Principal, Depends(require("packages.write"))]
Mover = Annotated[Principal, Depends(require("packages.status"))]
Manifester = Annotated[Principal, Depends(require("manifests.write"))]


# ------------------------------------------------------------------------------------------------ helpers
def get_pkg(db, t, package_id: str) -> PackageRow:
    p = db.get(PackageRow, package_id)
    if p is None or p.tenant_id != t.id:
        raise HTTPException(404, "package not found")
    return p


def next_hawb(db, t) -> str:
    """Courier guía (house air waybill): PREFIX + YY + 7-digit sequence, e.g. RA260001234."""
    year = date.today().year
    return f"{t.casillero_prefix}{year % 100:02d}{next_sequence(db, t.id, f'hawb-{year}'):07d}"


def rate_card(db, t):
    from cargamesh_common.domain import RateCard

    row = db.get(RateCardRow, t.id)
    if row is not None:
        return RateCard(**row.data)
    card = load_rate_cards().get(t.id)
    if card is None:
        raise HTTPException(409, "no rate card configured for this courier")
    return card


def remeasure(db, t, p: PackageRow) -> None:
    card = rate_card(db, t)
    _, p.volumetric_lb, p.billable_lb = billable_weight(p.weight_lb, p.length_in, p.width_in, p.height_in,
                                                        divisor=card.volumetric_divisor, min_lb=card.min_lb)


def detail(db, t, p: PackageRow) -> dict:
    events = db.scalars(select(TrackingEventRow).where(TrackingEventRow.package_id == p.id)
                        .order_by(TrackingEventRow.ts, TrackingEventRow.id))
    notes = db.scalars(select(NoteRow).where(NoteRow.package_id == p.id).order_by(NoteRow.created_at))
    sheet = db.get(BillingInvoiceRow, p.billing_invoice_id) if p.billing_invoice_id else None
    doc = db.get(FiscalDocumentRow, p.fiscal_document_id) if p.fiscal_document_id else None
    customer = db.get(ClientRow, p.client_id) if p.client_id else None
    supplier = db.get(SupplierRow, p.supplier_id) if p.supplier_id else None
    manifest = db.get(ManifestRow, p.manifest_id) if p.manifest_id else None
    return S.package(p, {
        "events": [S.event(e) for e in events],
        "notes": [{"author": n.author, "body": n.body, "created_at": S.ts(n.created_at)} for n in notes],
        "charges": ({"number": sheet.number, "lines": sheet.lines, "total_usd": sheet.total_usd,
                     "total_dop": sheet.total_dop, "approval_id": sheet.approval_id} if sheet else None),
        "invoice": ({"id": doc.id, "number": doc.number, "encf": doc.encf, "status": doc.status,
                     "total_dop": S.m(doc.total_dop), "balance_dop": S.m(balance(doc))} if doc else None),
        "customer": ({"id": customer.id, "name": customer.name, "casillero": customer.casillero,
                      "phone": customer.mobile or customer.phone, "delivery_mode": customer.delivery_mode}
                     if customer else None),
        "supplier_name": supplier.name if supplier else p.merchant,
        "manifest_number": manifest.number if manifest else None,
    })


# ------------------------------------------------------------------------------------------------ list / get
@router.get("/packages")
def list_packages(db: Db, t: Tenant, _: Reader, status: str | None = None, customer_id: str | None = None,
                  manifest_id: str | None = None, branch_id: str | None = None, q: str = "",
                  received_from: date | None = None, received_to: date | None = None, uninvoiced: bool = False,
                  limit: int = Query(100, le=1000), offset: int = 0) -> dict:
    stmt = select(PackageRow).where(PackageRow.tenant_id == t.id)
    if status:
        stmt = stmt.where(PackageRow.status.in_(status.split(",")))
    if customer_id:
        stmt = stmt.where(PackageRow.client_id == customer_id)
    if manifest_id:
        stmt = stmt.where(PackageRow.manifest_id == manifest_id)
    if branch_id:
        stmt = stmt.where(PackageRow.branch_id == branch_id)
    if uninvoiced:
        stmt = stmt.where(PackageRow.fiscal_document_id.is_(None), PackageRow.billing_invoice_id.is_not(None))
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(PackageRow.tracking.ilike(like), PackageRow.hawb.ilike(like),
                              PackageRow.casillero.ilike(like), PackageRow.description.ilike(like),
                              PackageRow.merchant.ilike(like)))
    if received_from:
        stmt = stmt.where(PackageRow.received_at >= datetime.combine(received_from, datetime.min.time()))
    if received_to:
        stmt = stmt.where(PackageRow.received_at <= datetime.combine(received_to, datetime.max.time()))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = list(db.scalars(stmt.order_by(PackageRow.received_at.desc()).limit(limit).offset(offset)))
    names = dict(db.execute(select(ClientRow.id, ClientRow.name).where(
        ClientRow.id.in_({r.client_id for r in rows if r.client_id}))).all())
    return {"items": [S.package(r, {"customer_name": names.get(r.client_id)}) for r in rows], "total": total}


@router.get("/packages/{package_id}")
def get_package(package_id: str, db: Db, t: Tenant, _: Reader) -> dict:
    return detail(db, t, get_pkg(db, t, package_id))


# ------------------------------------------------------------------------------------------------ Miami intake
@router.post("/packages/receive", status_code=201)
def receive(body: S.ReceiveIn, request: Request, db: Db, t: Tenant, who: Writer) -> dict:
    tracking = normalize_tracking(body.tracking)
    if not tracking:
        raise HTTPException(422, "tracking is empty")
    if db.scalars(select(PackageRow).where(PackageRow.tenant_id == t.id, PackageRow.tracking == tracking)).first():
        raise HTTPException(409, f"tracking {tracking} was already received")
    customer = db.get(ClientRow, body.customer_id) if body.customer_id else None
    if body.customer_id and (customer is None or customer.tenant_id != t.id):
        raise HTTPException(404, "customer not found")
    supplier = db.get(SupplierRow, body.supplier_id) if body.supplier_id else None
    if body.use_cargamesh:  # the agents resolve the consignee, match the pre-alert, value and bill
        label = body.consignee_label or (f"{customer.casillero} {customer.name}" if customer else "")
        scan = {"tenant_id": t.id, "tracking": tracking, "weight_lb": body.weight_lb, "length_in": body.length_in,
                "width_in": body.width_in, "height_in": body.height_in, "consignee_label": label,
                "description": body.description, "merchant": supplier.name if supplier else body.merchant}
        run = ai.submit_scan(scan)
        record_audit(db, t.id, who.actor, "package.sent_to_cargamesh", "package", tracking, {"run_id": run})
        db.commit()
        return {"mode": "cargamesh", "run_id": run, "tracking": tracking}
    if customer is None and body.consignee_label:
        if m := re.search(rf"\b{re.escape(t.casillero_prefix)}[-\s]?(\d{{4,6}})\b", body.consignee_label.upper()):
            customer = db.scalars(select(ClientRow).where(
                ClientRow.tenant_id == t.id, ClientRow.casillero == f"{t.casillero_prefix}-{m.group(1)}")).first()
    p = PackageRow(id=f"pkg_{uuid.uuid4().hex[:12]}", tenant_id=t.id, tracking=tracking,
                   carrier=detect_carrier(tracking), client_id=customer.id if customer else None,
                   casillero=customer.casillero if customer else None, status=PS.RECEIVED_MIA,
                   merchant=supplier.name if supplier else body.merchant, supplier_id=body.supplier_id,
                   description=body.description, weight_lb=body.weight_lb, length_in=body.length_in,
                   width_in=body.width_in, height_in=body.height_in, pieces=body.pieces,
                   declared_value_usd=body.declared_value_usd, purchase_date=body.purchase_date,
                   warehouse_location=body.warehouse_location, branch_id=customer.branch_id if customer else None,
                   hawb=next_hawb(db, t), source="manual")
    remeasure(db, t, p)
    db.add(p)
    db.flush()
    transition_event(db, p, PS.RECEIVED_MIA, who, "Miami, FL")
    if customer is None:
        transition(db, p, PS.ON_HOLD, actor=who.actor, location="Miami, FL", note="casillero no identificado")
        p.hold_reason = HoldReason.UNIDENTIFIED_CONSIGNEE
    record_audit(db, t.id, who.actor, "package.received", "package", p.id, {"tracking": tracking, "hawb": p.hawb})
    db.commit()
    return {"mode": "manual", **detail(db, t, p)}


def transition_event(db, p: PackageRow, status: str, who: Principal, location: str) -> None:
    from ..lifecycle import record_event

    record_event(db, p, status, actor=who.actor, location=location)


@router.patch("/packages/{package_id}")
def update_package(package_id: str, body: S.PackageUpdateIn, db: Db, t: Tenant, who: Writer) -> dict:
    p = get_pkg(db, t, package_id)
    data = body.model_dump(exclude_unset=True)
    if "customer_id" in data:
        c = db.get(ClientRow, data.pop("customer_id")) if body.customer_id else None
        if body.customer_id and (c is None or c.tenant_id != t.id):
            raise HTTPException(404, "customer not found")
        if p.fiscal_document_id:
            raise HTTPException(409, "the package is already invoiced; credit the invoice before reassigning")
        p.client_id, p.casillero = (c.id, c.casillero) if c else (None, None)
        if c and not p.branch_id:
            p.branch_id = c.branch_id
    if "supplier_id" in data and body.supplier_id:
        s = db.get(SupplierRow, body.supplier_id)
        if s is None or s.tenant_id != t.id:
            raise HTTPException(404, "supplier not found")
        p.merchant = s.name
    if p.billing_invoice_id and {"weight_lb", "length_in", "width_in", "height_in"} & data.keys():
        raise HTTPException(409, "weights are locked once charges are calculated")
    for k, v in data.items():
        setattr(p, k, v)
    remeasure(db, t, p)
    record_audit(db, t.id, who.actor, "package.updated", "package", p.id, {"fields": sorted(body.model_fields_set)})
    db.commit()
    return detail(db, t, p)


@router.post("/packages/{package_id}/charges")
def manual_charges(package_id: str, body: S.ChargeIn, db: Db, t: Tenant, who: Writer) -> dict:
    """Value the package and produce its charge sheet by hand (the agents do this automatically)."""
    p = get_pkg(db, t, package_id)
    if p.billing_invoice_id:
        raise HTTPException(409, "charges already calculated")
    if p.client_id is None:
        raise HTTPException(409, "assign the package to a customer first")
    if p.status not in (PS.RECEIVED_MIA, PS.PREALERT_MATCHED, PS.INVOICE_VERIFIED, PS.CLASSIFIED, PS.VALUED,
                        PS.ON_HOLD):
        raise HTTPException(409, f"cannot value a package that is {p.status}")
    card = rate_card(db, t)
    rules = load_tariff_rules()
    freight = quote_billing(card, weight_lb=p.weight_lb, length_in=p.length_in, width_in=p.width_in,
                            height_in=p.height_in, customs_value_usd=body.customs_value_usd, duties_usd=0).freight_usd
    if body.duties_usd is None:
        cat = rules.category(body.category or "general")
        item = ClassifiedItem(description=p.description or cat.name_es, value_usd=body.customs_value_usd,
                              category=cat.id, hs_code=cat.hs_code, arancel=cat.arancel, isc=cat.isc,
                              itbis_exempt=cat.itbis_exempt, restriction=cat.restriction)
        dq = quote_duties([item], rules, freight)
        duties, p.duties_detail, p.categories = dq.total_duties_usd, dq.model_dump(mode="json"), [cat.id]
    else:
        duties = body.duties_usd
    q = quote_billing(card, weight_lb=p.weight_lb, length_in=p.length_in, width_in=p.width_in, height_in=p.height_in,
                      customs_value_usd=body.customs_value_usd, duties_usd=duties)
    p.customs_value_usd, p.duties_usd, p.billable_lb, p.volumetric_lb = (body.customs_value_usd, duties,
                                                                         q.billable_lb, q.volumetric_lb)
    if p.status == PS.ON_HOLD:
        transition(db, p, PS.RECEIVED_MIA, actor=who.actor, location="Miami, FL", note="liberado")
    transition(db, p, PS.VALUED, actor=who.actor, location="Miami, FL")
    number = next_sequence(db, t.id, "invoice")
    sheet = BillingInvoiceRow(id=f"inv_{uuid.uuid4().hex[:12]}", tenant_id=t.id, package_id=p.id,
                              client_id=p.client_id, number=f"{t.casillero_prefix}-{now().year}-{number:06d}",
                              ncf="", lines=q.model_dump(mode="json"), total_usd=q.total_usd, total_dop=q.total_dop,
                              fx_dop_per_usd=q.fx_dop_per_usd)
    db.add(sheet)
    p.billing_invoice_id, p.billing_total_usd = sheet.id, q.total_usd
    transition(db, p, PS.READY_FOR_DISPATCH, actor=who.actor, location="Miami, FL")
    record_audit(db, t.id, who.actor, "package.charged", "package", p.id, {"total_usd": q.total_usd})
    db.commit()
    return detail(db, t, p)


# ------------------------------------------------------------------------------------------------ status
@router.post("/packages/{package_id}/status")
def set_status(package_id: str, body: S.StatusIn, db: Db, t: Tenant, who: Mover) -> dict:
    p = get_pkg(db, t, package_id)
    if body.status == PS.DELIVERED:
        raise HTTPException(422, "use POST /deliver to record who received the package")
    if body.status == PS.MANIFESTED:
        raise HTTPException(422, "add the package to a manifest instead")
    transition(db, p, body.status, actor=who.actor, location=body.location, note=body.note)
    record_audit(db, t.id, who.actor, "package.status", "package", p.id, {"status": body.status})
    db.commit()
    return detail(db, t, p)


@router.post("/packages/bulk-status")
def bulk_status(body: S.BulkStatusIn, db: Db, t: Tenant, who: Mover) -> dict:
    if body.status in (PS.DELIVERED, PS.MANIFESTED):
        raise HTTPException(422, f"{body.status} cannot be set in bulk")
    moved, errors = 0, []
    for pid in body.package_ids:
        p = db.get(PackageRow, pid)
        if p is None or p.tenant_id != t.id:
            errors.append({"package_id": pid, "error": "not found"})
            continue
        try:
            transition(db, p, body.status, actor=who.actor, location=body.location, note=body.note)
            moved += 1
        except HTTPException as exc:
            errors.append({"package_id": pid, "tracking": p.tracking, "error": exc.detail})
    record_audit(db, t.id, who.actor, "package.bulk_status", "package", "*", {"status": body.status, "moved": moved})
    db.commit()
    return {"moved": moved, "errors": errors}


@router.post("/packages/{package_id}/hold")
def hold(package_id: str, body: S.HoldIn, db: Db, t: Tenant, who: Mover) -> dict:
    p = get_pkg(db, t, package_id)
    try:
        reason = HoldReason(body.reason)
    except ValueError:
        raise HTTPException(422, f"reason must be one of {[r.value for r in HoldReason]}") from None
    transition(db, p, PS.ON_HOLD, actor=who.actor, note=body.note)
    p.hold_reason = reason
    record_audit(db, t.id, who.actor, "package.hold", "package", p.id, {"reason": reason})
    db.commit()
    return detail(db, t, p)


@router.post("/packages/{package_id}/deliver")
def deliver(package_id: str, body: S.DeliverIn, db: Db, t: Tenant, who: Mover) -> dict:
    p = get_pkg(db, t, package_id)
    doc = db.get(FiscalDocumentRow, p.fiscal_document_id) if p.fiscal_document_id else None
    customer = db.get(ClientRow, p.client_id) if p.client_id else None
    on_credit = customer is not None and customer.payment_terms_days > 0
    paid = doc is not None and doc.status in PAYABLE_STATUSES and balance(doc) <= 0
    if not (paid or on_credit):
        if not (body.allow_unpaid and who.can("invoices.issue")):
            raise HTTPException(409, "the package's invoice is not paid; collect payment first "
                                     "(or a cashier/manager may release it unpaid)")
    transition(db, p, PS.DELIVERED, actor=who.actor, note=body.note)
    p.delivered_to = body.delivered_to
    record_audit(db, t.id, who.actor, "package.delivered", "package", p.id,
                 {"to": body.delivered_to, "paid": paid, "on_credit": on_credit})
    db.commit()
    return detail(db, t, p)


@router.post("/packages/{package_id}/notes", status_code=201)
def add_note(package_id: str, body: S.NoteIn, db: Db, t: Tenant, who: Reader) -> dict:
    p = get_pkg(db, t, package_id)
    db.add(NoteRow(tenant_id=t.id, package_id=p.id, author=who.name, body=body.body))
    db.commit()
    return detail(db, t, p)


@router.get("/packages/{package_id}/label.pdf")
def label(package_id: str, db: Db, t: Tenant, _: Reader) -> Response:
    p = get_pkg(db, t, package_id)
    if not p.hawb:
        p.hawb = next_hawb(db, t)
        db.commit()
    c = db.get(ClientRow, p.client_id) if p.client_id else None
    b = db.get(BranchRow, p.branch_id) if p.branch_id else None
    pdf = printing.label_pdf(tenant_name=t.name, hawb=p.hawb, tracking=p.tracking, casillero=p.casillero or "",
                             customer=c.name if c else "", branch=b.name if b else "—", weight_lb=p.weight_lb,
                             pieces=p.pieces, description=p.description,
                             received=p.received_at.strftime("%d-%m-%Y %H:%M"))
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="label-{p.hawb}.pdf"'})


# ------------------------------------------------------------------------------------------------ manifests
MANIFEST_FLOW = {  # manifest status → (allowed from, package status to apply or None)
    "closed": ({"open"}, None),
    "departed": ({"closed"}, PS.IN_TRANSIT),
    "arrived": ({"departed"}, PS.ARRIVED_DR),
    "in_customs": ({"arrived"}, PS.IN_CUSTOMS),
    "released": ({"arrived", "in_customs"}, PS.CUSTOMS_RELEASED),
    "distributed": ({"released"}, PS.AT_BRANCH),
}
DESTINATION_CITY = {"SDQ": "Santo Domingo", "STI": "Santiago", "PUJ": "Punta Cana", "POP": "Puerto Plata",
                    "LRM": "La Romana", "HAINA": "Haina", "CAUCEDO": "Caucedo"}


def get_manifest(db, t, manifest_id: str) -> ManifestRow:
    m = db.get(ManifestRow, manifest_id)
    if m is None or m.tenant_id != t.id:
        raise HTTPException(404, "manifest not found")
    return m


def manifest_totals(db, m: ManifestRow) -> dict:
    row = db.execute(select(func.count(), func.coalesce(func.sum(PackageRow.weight_lb), 0),
                            func.coalesce(func.sum(PackageRow.billable_lb), 0),
                            func.coalesce(func.sum(PackageRow.pieces), 0))
                     .where(PackageRow.manifest_id == m.id)).one()
    return {"packages": row[0], "weight_lb": round(float(row[1]), 2), "billable_lb": round(float(row[2]), 2),
            "pieces": int(row[3])}


@router.get("/manifests", tags=["manifests"])
def list_manifests(db: Db, t: Tenant, _: Reader, status: str | None = None, limit: int = Query(50, le=500)) -> dict:
    stmt = select(ManifestRow).where(ManifestRow.tenant_id == t.id)
    if status:
        stmt = stmt.where(ManifestRow.status.in_(status.split(",")))
    rows = db.scalars(stmt.order_by(ManifestRow.created_at.desc()).limit(limit))
    return {"items": [S.manifest(m, manifest_totals(db, m)) for m in rows]}


@router.post("/manifests", status_code=201, tags=["manifests"])
def create_manifest(body: S.ManifestIn, db: Db, t: Tenant, who: Manifester) -> dict:
    year = date.today().year
    number = next_sequence(db, t.id, f"manifest-{year}")
    m = ManifestRow(id=f"mf_{uuid.uuid4().hex[:10]}", tenant_id=t.id,
                    number=f"{t.casillero_prefix}-M{year % 100:02d}-{number:04d}", created_by=who.name,
                    **body.model_dump())
    db.add(m)
    record_audit(db, t.id, who.actor, "manifest.created", "manifest", m.id, {"number": m.number})
    db.commit()
    return S.manifest(m, manifest_totals(db, m))


@router.get("/manifests/{manifest_id}", tags=["manifests"])
def get_manifest_detail(manifest_id: str, db: Db, t: Tenant, _: Reader) -> dict:
    m = get_manifest(db, t, manifest_id)
    pkgs = list(db.scalars(select(PackageRow).where(PackageRow.manifest_id == m.id).order_by(PackageRow.casillero)))
    names = dict(db.execute(select(ClientRow.id, ClientRow.name).where(
        ClientRow.id.in_({p.client_id for p in pkgs if p.client_id}))).all())
    return S.manifest(m, {**manifest_totals(db, m),
                          "items": [S.package(p, {"customer_name": names.get(p.client_id)}) for p in pkgs]})


@router.post("/manifests/{manifest_id}/packages", tags=["manifests"])
def add_to_manifest(manifest_id: str, body: S.ManifestPackagesIn, db: Db, t: Tenant, who: Manifester) -> dict:
    m = get_manifest(db, t, manifest_id)
    if m.status != "open":
        raise HTTPException(409, f"manifest {m.number} is {m.status}")
    added, errors = 0, []
    for pid in body.package_ids:
        p = db.get(PackageRow, pid)
        if p is None or p.tenant_id != t.id:
            errors.append({"package_id": pid, "error": "not found"})
        elif p.status != PS.READY_FOR_DISPATCH:
            errors.append({"package_id": pid, "tracking": p.tracking, "error": f"status is {p.status}"})
        else:
            transition(db, p, PS.MANIFESTED, actor=who.actor, location="Miami, FL", note=m.number)
            p.manifest_id = m.id
            added += 1
    db.commit()
    return {"added": added, "errors": errors, **S.manifest(m, manifest_totals(db, m))}


@router.delete("/manifests/{manifest_id}/packages/{package_id}", tags=["manifests"])
def remove_from_manifest(manifest_id: str, package_id: str, db: Db, t: Tenant, who: Manifester) -> dict:
    m = get_manifest(db, t, manifest_id)
    p = get_pkg(db, t, package_id)
    if m.status != "open" or p.manifest_id != m.id:
        raise HTTPException(409, "only packages on an open manifest can be removed")
    transition(db, p, PS.READY_FOR_DISPATCH, actor=who.actor, location="Miami, FL", note=f"retirado de {m.number}")
    p.manifest_id = None
    db.commit()
    return S.manifest(m, manifest_totals(db, m))


@router.post("/manifests/{manifest_id}/advance", tags=["manifests"])
def advance_manifest(manifest_id: str, body: S.ManifestAdvanceIn, db: Db, t: Tenant, who: Manifester) -> dict:
    m = get_manifest(db, t, manifest_id)
    allowed, pkg_status = MANIFEST_FLOW[body.to]
    if m.status not in allowed:
        raise HTTPException(409, f"manifest is {m.status}; cannot go to {body.to}")
    pkgs = list(db.scalars(select(PackageRow).where(PackageRow.manifest_id == m.id)))
    if body.to == "closed" and not pkgs:
        raise HTTPException(409, "cannot close an empty manifest")
    location = "Miami, FL" if body.to in ("closed", "departed") else DESTINATION_CITY.get(m.destination, m.destination)
    moved, skipped = 0, []
    if pkg_status:
        for p in pkgs:
            try:
                transition(db, p, pkg_status, actor=who.actor, location=location, note=body.note)
                if pkg_status == PS.AT_BRANCH and p.branch_id:
                    b = db.get(BranchRow, p.branch_id)
                    if b:
                        db.add(TrackingEventRow(tenant_id=t.id, package_id=p.id, status=PS.AT_BRANCH,
                                                location=b.city or b.name, description=f"Sucursal: {b.name}",
                                                actor=who.actor))
                moved += 1
            except HTTPException:  # e.g. held by customs: stays behind
                skipped.append(p.tracking)
    m.status = body.to
    if body.to == "departed":
        m.departure_at = body.at or now()
    if body.to == "arrived":
        m.arrival_at = body.at or now()
    record_audit(db, t.id, who.actor, f"manifest.{body.to}", "manifest", m.id, {"moved": moved, "skipped": skipped})
    db.commit()
    return {**S.manifest(m, manifest_totals(db, m)), "moved": moved, "skipped": skipped}


@router.get("/manifests/{manifest_id}/export.csv", tags=["manifests"])
def manifest_csv(manifest_id: str, db: Db, t: Tenant, _: Reader) -> Response:
    """Manifest listing for the airline / customs broker (one row per package)."""
    import csv
    import io

    m = get_manifest(db, t, manifest_id)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["HAWB", "Tracking", "Casillero", "Consignatario", "Descripcion", "Piezas", "Peso lb",
                "Valor aduana USD", "Categorias"])
    for p in db.scalars(select(PackageRow).where(PackageRow.manifest_id == m.id).order_by(PackageRow.hawb)):
        c = db.get(ClientRow, p.client_id) if p.client_id else None
        w.writerow([p.hawb, p.tracking, p.casillero or "", c.name if c else "", p.description, p.pieces,
                    f"{p.weight_lb:.2f}", f"{Decimal(str(p.customs_value_usd or 0)):.2f}", " ".join(p.categories or [])])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{m.number}.csv"'})
