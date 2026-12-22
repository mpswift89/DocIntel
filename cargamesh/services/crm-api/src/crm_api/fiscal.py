"""Fiscal documents (DGII e-CF): from a customer's packages to an accepted e-CF.

Flow: draft (lines from each package's charge sheet, converted to DOP at the invoice FX rate)
      → issue: take the next e-NCF of an authorized, unexpired range; build the XML; sign it
      → submit: E32 below RD$250,000 → RFCE summary service; everything else → reception, then status by trackId
      → accepted | accepted_conditional (valid) | rejected | sent (still processing)

When DGII cannot be reached, the document stays `signed` (contingency). `POST /submit` retries it later with the
same e-NCF and signature. A rejection with secuenciaUtilizada=false lets the same e-NCF be re-signed after a fix;
otherwise the e-NCF is burned and goes to the 608.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from cargamesh_common.settings import get_settings
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import vault
from .db import BillingInvoiceRow, ClientRow, PackageRow, RateCardRow, TenantRow, next_sequence, now
from .dgii import ecf_xml as X
from .dgii.gateway import DgiiError, DgiiGateway, DgiiSimulator, HttpDgiiGateway
from .dgii.signing import Signer, SigningError, make_test_p12
from .models import CompanyRow, FiscalDocumentRow, FiscalLineRow, FxRateRow, NcfRangeRow, VoidedNcfRow

ZERO = Decimal("0.00")
VALID_STATUSES = ("accepted", "accepted_conditional")
# In contingency (DGII down) the customer pays and leaves; DGII accepts the invoice when it is resubmitted.
PAYABLE_STATUSES = (*VALID_STATUSES, "signed", "sent")
OPEN_STATUSES = ("draft", "signed", "sent", "rejected")

# Charge-sheet keys → invoice line (description es-DO, is_service, kind)
CHARGES: list[tuple[str, str, bool, str]] = [
    ("freight_usd", "Flete aéreo Miami–RD", True, "freight"),
    ("fuel_usd", "Recargo por combustible", True, "fuel"),
    ("handling_usd", "Manejo y despacho", True, "handling"),
    ("insurance_usd", "Seguro de carga", True, "insurance"),
    ("duties_usd", "Impuestos aduanales (DGA) pagados por cuenta del cliente", False, "duties"),
]


# ---------------------------------------------------------------------------------------------- company
def company(db: Session, tenant: TenantRow) -> CompanyRow:
    row = db.get(CompanyRow, tenant.id)
    if row is None:
        row = CompanyRow(tenant_id=tenant.id, legal_name=tenant.name, trade_name=tenant.name)
        db.add(row)
        db.flush()
    return row


def issuer(c: CompanyRow) -> X.Issuer:
    return X.Issuer(rnc=c.rnc, legal_name=c.legal_name, address=c.address, trade_name=c.trade_name,
                    municipio=c.municipio_code, provincia=c.provincia_code, phone=c.phone, email=c.email,
                    website=c.website, activity=c.economic_activity)


def require_fiscal_profile(c: CompanyRow) -> None:
    missing = [n for n, v in (("RNC", c.rnc), ("razón social", c.legal_name), ("dirección", c.address)) if not v]
    if missing or not X.valid_rnc(c.rnc):
        raise HTTPException(409, "complete the company fiscal profile first (Settings → Company): "
                                 + ", ".join(missing or ["valid RNC"]))


def store_certificate(c: CompanyRow, p12: bytes, password: str) -> Signer:
    signer = Signer.from_p12(p12, password)  # raises SigningError on a bad file / password
    if c.dgii_environment in X.ENVIRONMENTS and signer.is_test:
        raise SigningError("a test certificate cannot be used with a real DGII environment")
    c.cert_p12_enc, c.cert_password_enc = vault.encrypt(p12), vault.encrypt(password.encode())
    c.cert_subject, c.cert_expires_at = signer.subject, signer.not_after.replace(tzinfo=None)
    return signer


def signer_for(c: CompanyRow) -> Signer:
    if not c.cert_p12_enc:
        if c.dgii_environment != "simulator":
            raise HTTPException(409, "upload the company's DGII signing certificate (.p12) in Settings → DGII")
        store_certificate(c, make_test_p12("simulator", c.rnc or "000000000"), "simulator")  # dev convenience
    try:
        signer = Signer.from_p12(vault.decrypt(c.cert_p12_enc), vault.decrypt(c.cert_password_enc).decode())
    except (SigningError, vault.VaultError) as exc:
        raise HTTPException(409, f"signing certificate unusable: {exc}") from None
    if c.dgii_environment != "simulator" and signer.is_test:
        raise HTTPException(409, "a test certificate cannot sign for a real DGII environment")
    return signer


def gateway_for(app_state: Any, c: CompanyRow, signer: Signer) -> DgiiGateway:
    if c.dgii_environment == "simulator":
        if getattr(app_state, "dgii_simulator", None) is None:
            app_state.dgii_simulator = DgiiSimulator(get_settings().dgii_simulator_processing_s)
        return app_state.dgii_simulator
    cache: dict = app_state.__dict__.setdefault("dgii_gateways", {})
    key = (c.tenant_id, c.dgii_environment, c.cert_subject, c.cert_expires_at)
    if key not in cache:
        factory = getattr(app_state, "dgii_http_factory", None)  # tests inject a transport
        cache[key] = factory(c.dgii_environment, signer) if factory else HttpDgiiGateway(c.dgii_environment, signer)
    return cache[key]


# ---------------------------------------------------------------------------------------------- numbering
def next_encf(db: Session, tenant_id: str, ecf_type: int, on: date) -> tuple[str, date]:
    """Take the next e-NCF from the oldest active, unexpired, non-exhausted range (row-locked)."""
    ranges = db.scalars(select(NcfRangeRow).where(
        NcfRangeRow.tenant_id == tenant_id, NcfRangeRow.ecf_type == ecf_type, NcfRangeRow.active.is_(True),
        NcfRangeRow.expires_on >= on).order_by(NcfRangeRow.expires_on, NcfRangeRow.seq_from).with_for_update())
    for r in ranges:
        if r.next_seq <= r.seq_to:
            seq = r.next_seq
            r.next_seq += 1
            db.flush()
            return X.make_encf(ecf_type, seq), r.expires_on
    raise HTTPException(409, f"no authorized e-NCF range left for type E{ecf_type} "
                             "(request one in DGII's Oficina Virtual, then add it in Settings → e-NCF ranges)")


def fx_rate(db: Session, tenant_id: str, on: date) -> Decimal:
    row = db.scalars(select(FxRateRow).where(FxRateRow.tenant_id == tenant_id, FxRateRow.day <= on)
                     .order_by(FxRateRow.day.desc()).limit(1)).first()
    if row is not None:
        return row.usd_dop
    card = db.get(RateCardRow, tenant_id)
    if card and card.data.get("fx_dop_per_usd"):
        return X.money(card.data["fx_dop_per_usd"])
    raise HTTPException(409, "no USD→DOP exchange rate on file (Settings → Exchange rates)")


# ---------------------------------------------------------------------------------------------- drafts
def default_type(customer: ClientRow) -> int:
    return 31 if customer.wants_fiscal_credit and X.valid_rnc(customer.doc_number) and customer.fiscal_name else 32


def create_draft(db: Session, tenant: TenantRow, customer: ClientRow, package_ids: list[str], *, actor: str,
                 ecf_type: int | None = None, payment_type: int = 1, due_date: date | None = None,
                 extra_lines: list[dict] | None = None, notes: str = "", issue_date: date | None = None
                 ) -> FiscalDocumentRow:
    c = company(db, tenant)
    issue_date = issue_date or date.today()
    ecf_type = ecf_type or default_type(customer)
    if ecf_type not in (31, 32):
        raise HTTPException(422, "invoices are E31 or E32; credit notes are created from an invoice")
    if ecf_type == 31 and not (X.valid_rnc(customer.doc_number) and customer.fiscal_name):
        raise HTTPException(422, "E31 needs the customer's RNC/cédula and razón social (edit the customer)")
    if payment_type == 2 and due_date is None:
        due_date = issue_date + timedelta(days=customer.payment_terms_days or 30)
    fx = fx_rate(db, tenant.id, issue_date)
    pkgs = [db.get(PackageRow, pid) for pid in dict.fromkeys(package_ids)]
    lines: list[FiscalLineRow] = []
    for p in pkgs:
        if p is None or p.tenant_id != tenant.id:
            raise HTTPException(404, "package not found")
        if p.client_id != customer.id:
            raise HTTPException(409, f"package {p.tracking} belongs to another customer")
        if p.fiscal_document_id:
            other = db.get(FiscalDocumentRow, p.fiscal_document_id)
            if other is not None and other.status not in ("voided",):
                raise HTTPException(409, f"package {p.tracking} is already on invoice {other.number}")
        sheet = db.get(BillingInvoiceRow, p.billing_invoice_id) if p.billing_invoice_id else None
        if sheet is None:
            raise HTTPException(409, f"package {p.tracking} has no charge sheet yet (value it first)")
        for key, text, is_service, kind in CHARGES:
            usd = X.money(sheet.lines.get(key) or 0)
            if usd <= 0:
                continue
            dop = X.money(usd * fx)
            indicator = 1 if is_service else c.duties_billing_indicator
            lines.append(FiscalLineRow(package_id=p.id, kind=kind, description=f"{text} · {p.hawb or p.tracking}"[:80],
                                       is_service=is_service, billing_indicator=indicator, unit_price_dop=dop,
                                       amount_dop=dop, amount_usd=usd))
    for extra in extra_lines or []:
        price = X.money(extra.get("unit_price_dop") or 0)
        qty = X.money(extra.get("quantity") or 1)
        if price <= 0:
            raise HTTPException(422, "extra lines need a positive unit_price_dop")
        lines.append(FiscalLineRow(kind=extra.get("kind") or "other", description=str(extra.get("description"))[:80],
                                   is_service=bool(extra.get("is_service", True)),
                                   billing_indicator=int(extra.get("billing_indicator", 1)), quantity=qty,
                                   unit_price_dop=price, amount_dop=X.money(price * qty),
                                   amount_usd=X.money(price * qty / fx)))
    if not lines:
        raise HTTPException(422, "nothing to invoice")
    seq = next_sequence(db, tenant.id, f"fiscal-{issue_date.year}")
    doc = FiscalDocumentRow(
        id=f"fd_{uuid.uuid4().hex[:12]}", tenant_id=tenant.id, number=f"{tenant.casillero_prefix}-F-{issue_date.year}-{seq:06d}",
        ecf_type=ecf_type, encf="", customer_id=customer.id, issue_date=issue_date, due_date=due_date,
        payment_type=payment_type, fx_usd_dop=fx, dgii_environment=c.dgii_environment, created_by=actor, notes=notes,
        **buyer_fields(customer, ecf_type))
    db.add(doc)
    db.flush()
    attach_lines(db, doc, lines)
    for p in pkgs:
        p.fiscal_document_id = doc.id
    return doc


def buyer_fields(customer: ClientRow, ecf_type: int) -> dict[str, str]:
    doc_no = customer.doc_number or customer.cedula
    name = (customer.fiscal_name if ecf_type == 31 else "") or customer.name
    dtype = customer.doc_type if doc_no else ""
    return {"buyer_doc_type": dtype, "buyer_doc": doc_no, "buyer_name": name, "buyer_email": customer.email}


def attach_lines(db: Session, doc: FiscalDocumentRow, lines: list[FiscalLineRow]) -> None:
    for n, ln in enumerate(lines, 1):
        ln.document_id, ln.line_no = doc.id, n
        ln.itbis_dop = X.money(ln.amount_dop * Decimal("0.18")) if ln.billing_indicator == 1 else ZERO
        db.add(ln)
    db.flush()
    recompute(db, doc)


def doc_lines(db: Session, doc: FiscalDocumentRow) -> list[FiscalLineRow]:
    return list(db.scalars(select(FiscalLineRow).where(FiscalLineRow.document_id == doc.id)
                           .order_by(FiscalLineRow.line_no)))


def to_ecf(db: Session, doc: FiscalDocumentRow, c: CompanyRow, signed_at: datetime | None = None) -> X.Ecf:
    lines = [X.Line(name=ln.description, unit_price=ln.unit_price_dop, quantity=ln.quantity,
                    indicator=ln.billing_indicator, is_service=ln.is_service) for ln in doc_lines(db, doc)]
    passport = doc.buyer_doc_type == "passport"
    buyer = X.Buyer(doc="" if passport else doc.buyer_doc, foreign_id=doc.buyer_doc if passport else "",
                    name=doc.buyer_name, email=doc.buyer_email)
    return X.Ecf(ecf_type=doc.ecf_type, encf=doc.encf, issue_date=doc.issue_date, issuer=issuer(c), buyer=buyer,
                 lines=lines, seq_expires_on=doc.seq_expires_on, income_type=doc.income_type,
                 payment_type=doc.payment_type, payment_due=doc.due_date if doc.payment_type == 2 else None,
                 internal_number=doc.number, fx_usd=doc.fx_usd_dop, ref_encf=doc.ref_encf, ref_date=doc.ref_date,
                 ref_code=doc.ref_code, ref_reason=doc.ref_reason, signed_at=signed_at)


def recompute(db: Session, doc: FiscalDocumentRow) -> None:
    t = X.Ecf(ecf_type=doc.ecf_type, encf="", issue_date=doc.issue_date, issuer=X.Issuer("", "", ""),
              buyer=X.Buyer(), lines=[X.Line(name="", unit_price=ln.unit_price_dop, quantity=ln.quantity,
                                             indicator=ln.billing_indicator) for ln in doc_lines(db, doc)]).totals()
    doc.taxed_dop, doc.exempt_dop, doc.non_billable_dop, doc.itbis_dop = t.taxed, t.exempt, t.non_billable, t.itbis
    doc.total_dop = t.total + t.non_billable  # what the customer pays
    doc.total_usd = X.money(doc.total_dop / doc.fx_usd_dop)
    doc.dgii_route = "rfce" if doc.ecf_type == 32 and t.total < X.RFCE_THRESHOLD_DOP else "ecf"


# ---------------------------------------------------------------------------------------------- issuing
def issue(db: Session, app_state: Any, tenant: TenantRow, doc: FiscalDocumentRow) -> FiscalDocumentRow:
    if doc.status not in ("draft", "signed", "rejected"):
        raise HTTPException(409, f"invoice {doc.number} is {doc.status}")
    if doc.status == "rejected" and doc.sequence_consumed:
        raise HTTPException(409, "DGII burned this e-NCF: void it (608) and reissue the invoice")
    c = company(db, tenant)
    require_fiscal_profile(c)
    signer = signer_for(c)
    if doc.status in ("draft", "rejected"):
        if not doc.encf:
            doc.encf, doc.seq_expires_on = next_encf(db, tenant.id, doc.ecf_type, doc.issue_date)
        signed_at = now().replace(microsecond=0)
        ecf = to_ecf(db, doc, c, signed_at)
        try:
            signed = signer.sign(X.build_ecf(ecf))
        except X.EcfValidationError as exc:
            raise HTTPException(422, f"e-CF not valid: {exc}") from None
        doc.signed_xml, doc.security_code, doc.signed_at = signed.xml.decode(), signed.security_code, signed_at
        doc.qr_url = X.timbre_url(c.dgii_environment, ecf, ecf.totals().total, signed_at, signed.security_code)
        if doc.dgii_route == "rfce":
            doc.rfce_xml = signer.sign(X.build_rfce(ecf, signed.security_code)).xml.decode()
        doc.status, doc.dgii_environment, doc.dgii_messages = "signed", c.dgii_environment, []
        db.flush()
    return submit(db, app_state, tenant, doc, c, signer)


def submit(db: Session, app_state: Any, tenant: TenantRow, doc: FiscalDocumentRow, c: CompanyRow | None = None,
           signer: Signer | None = None) -> FiscalDocumentRow:
    c = c or company(db, tenant)
    gw = gateway_for(app_state, c, signer or signer_for(c))
    name = X.file_name(c.rnc, doc.encf)
    try:
        if doc.dgii_route == "rfce":
            r = gw.send_rfce(name, doc.rfce_xml.encode())
            apply_result(doc, r.get("codigo"), r.get("mensajes") or [], r.get("secuenciaUtilizada"))
            on_credit_note_accepted(db, doc)
        else:
            r = gw.send_ecf(name, doc.signed_xml.encode())
            if not r.get("trackId"):
                doc.dgii_messages = [{"valor": r.get("mensaje") or r.get("error") or "reception refused", "codigo": -1}]
                return doc
            doc.track_id, doc.status = r["trackId"], "sent"
            refresh(db, app_state, tenant, doc, c, gw)
    except DgiiError as exc:  # contingency: keep the signed document, retry later
        doc.dgii_messages = [{"valor": f"{exc} — se reintentará", "codigo": -1}]
    return doc


def refresh(db: Session, app_state: Any, tenant: TenantRow, doc: FiscalDocumentRow, c: CompanyRow | None = None,
            gw: DgiiGateway | None = None) -> FiscalDocumentRow:
    if doc.status != "sent" or not doc.track_id:
        return doc
    c = c or company(db, tenant)
    gw = gw or gateway_for(app_state, c, signer_for(c))
    r = gw.status(doc.track_id)
    if r.get("codigo") in (1, 2, 4):
        apply_result(doc, r["codigo"], r.get("mensajes") or [], r.get("secuenciaUtilizada"))
        on_credit_note_accepted(db, doc)
    else:
        doc.dgii_code, doc.dgii_messages = r.get("codigo"), r.get("mensajes") or []
    return doc


def apply_result(doc: FiscalDocumentRow, code: int | None, messages: list, sequence_used: bool | None) -> None:
    doc.dgii_code, doc.dgii_messages = code, messages
    doc.status = {1: "accepted", 4: "accepted_conditional", 2: "rejected"}.get(code or 0, doc.status)
    if code == 2:
        doc.sequence_consumed = bool(sequence_used if sequence_used is not None else True)


# ---------------------------------------------------------------------------------------------- credit notes
def credit_note(db: Session, tenant: TenantRow, original: FiscalDocumentRow, *, actor: str, reason: str, code: int,
                amount_dop: Decimal | None = None, issue_date: date | None = None) -> FiscalDocumentRow:
    """E34 against an accepted invoice: full (code 1, anula) or partial (code 3, corrige montos) by amount."""
    if original.status not in VALID_STATUSES or original.ecf_type not in (31, 32):
        raise HTTPException(409, "credit notes apply to accepted E31/E32 invoices")
    if code not in (1, 2, 3, 5):
        raise HTTPException(422, "CodigoModificacion must be 1, 2, 3 or 5")
    remaining = original.total_dop - original.credited_dop
    full = code == 1 or amount_dop is None
    amount = remaining if full else X.money(amount_dop)
    if amount <= 0 or amount > remaining:
        raise HTTPException(422, f"credit amount must be between 0 and {remaining}")
    issue_date = issue_date or date.today()
    src = doc_lines(db, original)
    factor = amount / original.total_dop
    lines = [FiscalLineRow(package_id=ln.package_id, kind=ln.kind, description=ln.description,
                           is_service=ln.is_service, billing_indicator=ln.billing_indicator, quantity=ln.quantity,
                           unit_price_dop=X.money(ln.unit_price_dop * factor),
                           amount_dop=X.money(ln.amount_dop * factor), amount_usd=X.money(ln.amount_usd * factor))
             for ln in src]
    seq = next_sequence(db, tenant.id, f"fiscal-{issue_date.year}")
    note = FiscalDocumentRow(
        id=f"fd_{uuid.uuid4().hex[:12]}", tenant_id=tenant.id, number=f"{tenant.casillero_prefix}-NC-{issue_date.year}-{seq:06d}",
        ecf_type=34, encf="", customer_id=original.customer_id, buyer_doc_type=original.buyer_doc_type,
        buyer_doc=original.buyer_doc, buyer_name=original.buyer_name, buyer_email=original.buyer_email,
        issue_date=issue_date, payment_type=1, income_type=original.income_type, fx_usd_dop=original.fx_usd_dop,
        dgii_environment=original.dgii_environment, ref_document_id=original.id, ref_encf=original.encf,
        ref_date=original.issue_date, ref_code=code, ref_reason=reason[:90], created_by=actor)
    db.add(note)
    db.flush()
    attach_lines(db, note, lines)
    if note.total_dop > remaining:  # rounding on proportional lines: trim the last line
        diff = note.total_dop - remaining
        last = lines[-1]
        last.amount_dop -= diff
        last.unit_price_dop = last.amount_dop
        recompute(db, note)
    return note


def on_credit_note_accepted(db: Session, note: FiscalDocumentRow) -> None:
    if note.ecf_type == 34 and note.ref_document_id and note.status in VALID_STATUSES:
        original = db.get(FiscalDocumentRow, note.ref_document_id)
        if original is not None and not note.notes.endswith("[applied]"):
            original.credited_dop = X.money(original.credited_dop + note.total_dop)
            note.notes = (note.notes + " [applied]").strip()


def balance(doc: FiscalDocumentRow) -> Decimal:
    return X.money(doc.total_dop - doc.paid_dop - doc.credited_dop)


# ---------------------------------------------------------------------------------------------- voiding
def void(db: Session, tenant: TenantRow, doc: FiscalDocumentRow, *, actor: str, void_type: str, reason: str
         ) -> FiscalDocumentRow:
    """Void a draft (no e-NCF yet), a signed-but-unsent invoice, or a rejected one whose e-NCF was burned.

    Accepted e-CF cannot be voided: issue an E34 credit note instead (DGII rule).
    """
    if doc.status in VALID_STATUSES or doc.status == "sent":
        raise HTTPException(409, "an e-CF DGII accepted (or is processing) cannot be voided: issue a credit note")
    if doc.status == "voided":
        return doc
    if doc.paid_dop > 0:
        raise HTTPException(409, "this invoice has payments: void them first, then the invoice")
    if doc.encf and (doc.status == "signed" or (doc.status == "rejected" and doc.sequence_consumed)):
        db.add(VoidedNcfRow(tenant_id=tenant.id, encf=doc.encf, voided_on=date.today(), void_type=void_type,
                            reason=reason[:250], document_id=doc.id, created_by=actor))
    doc.status = "voided"
    for p in db.scalars(select(PackageRow).where(PackageRow.fiscal_document_id == doc.id)):
        p.fiscal_document_id = None
    return doc

