"""Request models and JSON serializers for the CRM API (/v1/crm/*, /v1/auth/*).

Conventions (the macOS app's CRMKit decodes exactly these): ids are strings; timestamps are ISO-8601 UTC with "Z";
dates are YYYY-MM-DD; money is a decimal STRING with 2 places ("1234.50") so no client ever rounds through a float.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .db import ClientRow, PackageRow
from .models import (
    BranchRow,
    CompanyRow,
    ExpenseRow,
    FiscalDocumentRow,
    FiscalLineRow,
    ManifestRow,
    NcfRangeRow,
    PaymentRow,
    ReceivedEcfRow,
    SupplierRow,
    TrackingEventRow,
    UserRow,
)


def ts(v: datetime | None) -> str | None:
    return v.isoformat() + "Z" if v else None


def d(v: date | None) -> str | None:
    return v.isoformat() if v else None


def m(v: Decimal | None) -> str:
    return f"{(v or Decimal(0)):.2f}"


# ------------------------------------------------------------------------------------------- serializers
def user(r: UserRow) -> dict[str, Any]:
    return {"id": r.id, "tenant_id": r.tenant_id, "email": r.email, "full_name": r.full_name, "role": r.role,
            "active": r.active, "branch_id": r.branch_id, "last_login_at": ts(r.last_login_at),
            "created_at": ts(r.created_at)}


def branch(r: BranchRow) -> dict[str, Any]:
    return {"id": r.id, "code": r.code, "name": r.name, "kind": r.kind, "address": r.address, "city": r.city,
            "province": r.province, "phone": r.phone, "active": r.active}


def customer(r: ClientRow, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": r.id, "casillero": r.casillero, "name": r.name, "customer_type": r.customer_type,
        "first_name": r.first_name, "last_name": r.last_name, "doc_type": r.doc_type,
        "doc_number": r.doc_number or r.cedula, "fiscal_name": r.fiscal_name,
        "wants_fiscal_credit": r.wants_fiscal_credit, "email": r.email, "phone": r.phone, "mobile": r.mobile,
        "whatsapp": r.whatsapp, "address_line": r.address_line, "sector": r.sector, "city": r.city,
        "province": r.province, "address_reference": r.address_reference, "branch_id": r.branch_id,
        "delivery_mode": r.delivery_mode, "tier": r.tier, "credit_limit_dop": m(r.credit_limit_dop),
        "payment_terms_days": r.payment_terms_days, "status": r.status, "preferred_language": r.preferred_language,
        "marketing_opt_in": r.marketing_opt_in, "notes": r.notes, "created_at": ts(r.created_at),
        "updated_at": ts(r.updated_at), **(extra or {}),
    }


def package(r: PackageRow, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": r.id, "tracking": r.tracking, "hawb": r.hawb, "carrier": r.carrier, "customer_id": r.client_id,
        "casillero": r.casillero, "status": r.status, "hold_reason": r.hold_reason, "supplier_id": r.supplier_id,
        "merchant": r.merchant, "description": r.description, "purchase_date": d(r.purchase_date),
        "pieces": r.pieces, "weight_lb": r.weight_lb, "length_in": r.length_in, "width_in": r.width_in,
        "height_in": r.height_in, "volumetric_lb": r.volumetric_lb, "billable_lb": r.billable_lb,
        "declared_value_usd": r.declared_value_usd, "invoice_value_usd": r.invoice_value_usd,
        "customs_value_usd": r.customs_value_usd, "duties_usd": r.duties_usd, "categories": r.categories or [],
        "review_reasons": r.review_reasons or [], "billing_total_usd": r.billing_total_usd,
        "billing_invoice_id": r.billing_invoice_id, "fiscal_document_id": r.fiscal_document_id,
        "warehouse_location": r.warehouse_location, "branch_id": r.branch_id, "manifest_id": r.manifest_id,
        "customs_ref": r.customs_ref, "source": r.source, "received_at": ts(r.received_at),
        "delivered_at": ts(r.delivered_at), "delivered_to": r.delivered_to, "updated_at": ts(r.updated_at),
        **(extra or {}),
    }


def event(r: TrackingEventRow) -> dict[str, Any]:
    return {"id": r.id, "status": r.status, "location": r.location, "description": r.description,
            "actor": r.actor, "public": r.public, "ts": ts(r.ts)}


def manifest(r: ManifestRow, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": r.id, "number": r.number, "mode": r.mode, "mawb": r.mawb, "carrier": r.carrier,
            "flight_number": r.flight_number, "origin": r.origin, "destination": r.destination, "status": r.status,
            "departure_at": ts(r.departure_at), "arrival_at": ts(r.arrival_at), "notes": r.notes,
            "created_by": r.created_by, "created_at": ts(r.created_at), **(extra or {})}


def supplier(r: SupplierRow) -> dict[str, Any]:
    return {"id": r.id, "name": r.name, "kind": r.kind, "country": r.country, "rnc": r.rnc, "doc_type": r.doc_type,
            "website": r.website, "email": r.email, "phone": r.phone, "default_expense_type": r.default_expense_type,
            "notes": r.notes, "active": r.active}


def company(r: CompanyRow) -> dict[str, Any]:
    return {"rnc": r.rnc, "legal_name": r.legal_name, "trade_name": r.trade_name, "address": r.address,
            "municipio_code": r.municipio_code, "provincia_code": r.provincia_code, "phone": r.phone,
            "email": r.email, "website": r.website, "economic_activity": r.economic_activity,
            "dgii_environment": r.dgii_environment, "include_ecf_in_607": r.include_ecf_in_607,
            "duties_billing_indicator": r.duties_billing_indicator, "auto_issue_on_billing": r.auto_issue_on_billing,
            "invoice_footer": r.invoice_footer, "certificate": {
                "installed": bool(r.cert_p12_enc), "subject": r.cert_subject, "expires_at": ts(r.cert_expires_at),
                "is_test": "NOT VALID FOR DGII" in r.cert_subject}}


def ncf_range(r: NcfRangeRow) -> dict[str, Any]:
    return {"id": r.id, "ecf_type": r.ecf_type, "seq_from": r.seq_from, "seq_to": r.seq_to,
            "next_seq": r.next_seq, "remaining": max(0, r.seq_to - r.next_seq + 1), "expires_on": d(r.expires_on),
            "active": r.active, "authorization_ref": r.authorization_ref}


def line(r: FiscalLineRow) -> dict[str, Any]:
    return {"line_no": r.line_no, "package_id": r.package_id, "kind": r.kind, "description": r.description,
            "is_service": r.is_service, "billing_indicator": r.billing_indicator, "quantity": m(r.quantity),
            "unit_price_dop": m(r.unit_price_dop), "amount_dop": m(r.amount_dop), "itbis_dop": m(r.itbis_dop),
            "amount_usd": m(r.amount_usd)}


def document(r: FiscalDocumentRow, *, lines: list[FiscalLineRow] | None = None,
             payments: list[PaymentRow] | None = None) -> dict[str, Any]:
    out = {
        "id": r.id, "number": r.number, "ecf_type": r.ecf_type, "encf": r.encf, "customer_id": r.customer_id,
        "buyer_doc_type": r.buyer_doc_type, "buyer_doc": r.buyer_doc, "buyer_name": r.buyer_name,
        "issue_date": d(r.issue_date), "due_date": d(r.due_date), "payment_type": r.payment_type,
        "income_type": r.income_type, "fx_usd_dop": m(r.fx_usd_dop), "taxed_dop": m(r.taxed_dop),
        "exempt_dop": m(r.exempt_dop), "non_billable_dop": m(r.non_billable_dop), "itbis_dop": m(r.itbis_dop),
        "total_dop": m(r.total_dop), "total_usd": m(r.total_usd), "paid_dop": m(r.paid_dop),
        "credited_dop": m(r.credited_dop), "balance_dop": m(r.total_dop - r.paid_dop - r.credited_dop),
        "status": r.status, "dgii_route": r.dgii_route, "dgii_environment": r.dgii_environment,
        "track_id": r.track_id, "dgii_code": r.dgii_code, "dgii_messages": r.dgii_messages or [],
        "sequence_consumed": r.sequence_consumed, "security_code": r.security_code, "signed_at": ts(r.signed_at),
        "qr_url": r.qr_url, "ref_document_id": r.ref_document_id, "ref_encf": r.ref_encf,
        "ref_date": d(r.ref_date), "ref_code": r.ref_code, "ref_reason": r.ref_reason, "notes": r.notes,
        "buyer_receipt": r.buyer_receipt, "created_by": r.created_by, "created_at": ts(r.created_at),
    }
    if lines is not None:
        out["lines"] = [line(x) for x in lines]
    if payments is not None:
        out["payments"] = [payment(p) for p in payments]
    return out


def payment(r: PaymentRow) -> dict[str, Any]:
    return {"id": r.id, "document_id": r.document_id, "customer_id": r.customer_id, "paid_on": d(r.paid_on),
            "method": r.method, "amount_dop": m(r.amount_dop), "reference": r.reference,
            "received_by": r.received_by, "voided": r.voided, "created_at": ts(r.created_at)}


def expense(r: ExpenseRow, supplier_name: str = "") -> dict[str, Any]:
    return {"id": r.id, "supplier_id": r.supplier_id, "supplier_name": supplier_name, "ncf": r.ncf,
            "ncf_modified": r.ncf_modified, "issued_on": d(r.issued_on), "paid_on": d(r.paid_on),
            "expense_type": r.expense_type, "services_dop": m(r.services_dop), "goods_dop": m(r.goods_dop),
            "itbis_dop": m(r.itbis_dop), "itbis_withheld_dop": m(r.itbis_withheld_dop),
            "itbis_proportional_dop": m(r.itbis_proportional_dop), "itbis_to_cost_dop": m(r.itbis_to_cost_dop),
            "isr_withholding_type": r.isr_withholding_type, "isr_withheld_dop": m(r.isr_withheld_dop),
            "isc_dop": m(r.isc_dop), "other_taxes_dop": m(r.other_taxes_dop), "tip_dop": m(r.tip_dop),
            "payment_form": r.payment_form, "description": r.description, "created_at": ts(r.created_at)}


def received_ecf(r: ReceivedEcfRow, *, full: bool = False) -> dict[str, Any]:
    out = {"id": r.id, "issuer_rnc": r.issuer_rnc, "issuer_name": r.issuer_name, "ecf_type": r.ecf_type,
           "encf": r.encf, "ncf_modified": r.ncf_modified, "issue_date": d(r.issue_date),
           "services_dop": m(r.services_dop), "goods_dop": m(r.goods_dop), "itbis_dop": m(r.itbis_dop),
           "isc_dop": m(r.isc_dop), "total_dop": m(r.total_dop), "status": r.status,
           "reject_reason": r.reject_reason, "decided_by": r.decided_by, "decided_at": ts(r.decided_at),
           "sent_to_dgii": r.acecf_sent_dgii, "sent_to_supplier": r.acecf_sent_issuer,
           "delivery_error": r.delivery_error, "expense_id": r.expense_id, "trust_note": r.trust_note,
           "signer_subject": r.signer_subject, "dgii_environment": r.dgii_environment,
           "received_at": ts(r.received_at), "lines": r.lines or []}
    if full:
        out |= {"xml": r.xml, "arecf_xml": r.arecf_xml, "acecf_xml": r.acecf_xml}
    return out


# ------------------------------------------------------------------------------------------- inputs
Money = Decimal


class LoginIn(BaseModel):
    email: str
    password: str
    tenant_id: str | None = None
    client: str = ""


class PasswordIn(BaseModel):
    current_password: str
    new_password: str


class UserIn(BaseModel):
    email: str
    full_name: str
    role: str
    password: str | None = None
    branch_id: str | None = None
    active: bool = True


class BranchIn(BaseModel):
    code: str = Field(min_length=1, max_length=16)
    name: str
    kind: Literal["warehouse_mia", "branch"] = "branch"
    address: str = ""
    city: str = ""
    province: str = ""
    phone: str = ""
    active: bool = True


class CustomerIn(BaseModel):
    customer_type: Literal["individual", "company"] = "individual"
    first_name: str = ""
    last_name: str = ""
    name: str = ""  # company name, or computed from first + last
    doc_type: Literal["cedula", "rnc", "passport"] = "cedula"
    doc_number: str = ""
    fiscal_name: str = ""
    wants_fiscal_credit: bool = False
    email: str = ""
    phone: str = ""
    mobile: str = ""
    whatsapp: str = ""
    address_line: str = ""
    sector: str = ""
    city: str = ""
    province: str = ""
    address_reference: str = ""
    branch_id: str | None = None
    delivery_mode: Literal["pickup", "home"] = "pickup"
    tier: str = "standard"
    credit_limit_dop: Money = Decimal(0)
    payment_terms_days: int = Field(0, ge=0, le=120)
    status: Literal["active", "suspended", "closed"] = "active"
    preferred_language: Literal["es", "en"] = "es"
    marketing_opt_in: bool = False
    notes: str = ""

    @field_validator("doc_number")
    @classmethod
    def _digits(cls, v: str) -> str:
        return v.replace("-", "").replace(" ", "").strip()


class ReceiveIn(BaseModel):
    """Miami warehouse intake of one package (manual or 'with CargaMesh')."""

    tracking: str
    weight_lb: float = Field(gt=0, le=2000)
    length_in: float | None = Field(None, gt=0, le=200)
    width_in: float | None = Field(None, gt=0, le=200)
    height_in: float | None = Field(None, gt=0, le=200)
    pieces: int = Field(1, ge=1, le=99)
    customer_id: str | None = None
    consignee_label: str = ""
    merchant: str = ""
    supplier_id: str | None = None
    description: str = ""
    declared_value_usd: float | None = Field(None, ge=0)
    purchase_date: date | None = None
    warehouse_location: str = ""
    use_cargamesh: bool = False  # True: hand the scan to the CargaMesh agents instead of manual processing


class PackageUpdateIn(BaseModel):
    supplier_id: str | None = None
    merchant: str | None = None
    description: str | None = None
    purchase_date: date | None = None
    pieces: int | None = Field(None, ge=1, le=99)
    weight_lb: float | None = Field(None, gt=0, le=2000)
    length_in: float | None = None
    width_in: float | None = None
    height_in: float | None = None
    declared_value_usd: float | None = Field(None, ge=0)
    warehouse_location: str | None = None
    branch_id: str | None = None
    customer_id: str | None = None
    customs_ref: str | None = None


class ChargeIn(BaseModel):
    """Manual valuation → charge sheet (what the agents' billing step does automatically)."""

    customs_value_usd: float = Field(ge=0)
    duties_usd: float | None = Field(None, ge=0)  # None = estimate from the tariff category
    category: str | None = None


class StatusIn(BaseModel):
    status: str
    location: str = ""
    note: str = ""


class BulkStatusIn(StatusIn):
    package_ids: list[str] = Field(min_length=1, max_length=2000)


class DeliverIn(BaseModel):
    delivered_to: str = Field(min_length=2)
    note: str = ""
    allow_unpaid: bool = False


class HoldIn(BaseModel):
    reason: str
    note: str = ""


class NoteIn(BaseModel):
    body: str = Field(min_length=1, max_length=2000)


class ManifestIn(BaseModel):
    mode: Literal["air", "ocean"] = "air"
    mawb: str = ""
    carrier: str = ""
    flight_number: str = ""
    origin: str = "MIA"
    destination: Literal["SDQ", "STI", "PUJ", "POP", "LRM", "HAINA", "CAUCEDO"] = "SDQ"
    departure_at: datetime | None = None
    notes: str = ""


class ManifestPackagesIn(BaseModel):
    package_ids: list[str] = Field(min_length=1, max_length=5000)


class ManifestAdvanceIn(BaseModel):
    to: Literal["closed", "departed", "arrived", "in_customs", "released", "distributed"]
    at: datetime | None = None
    note: str = ""


class InvoiceIn(BaseModel):
    customer_id: str
    package_ids: list[str] = []
    ecf_type: Literal[31, 32] | None = None
    payment_type: Literal[1, 2, 3] = 1
    due_date: date | None = None
    issue_date: date | None = None
    extra_lines: list[dict[str, Any]] = []
    notes: str = ""
    issue_now: bool = True


class CreditNoteIn(BaseModel):
    reason: str = Field(min_length=3, max_length=90)
    code: Literal[1, 2, 3, 5] = 3
    amount_dop: Decimal | None = Field(None, gt=0)


class VoidIn(BaseModel):
    void_type: Literal["01", "02", "03", "04", "05", "06", "07", "08", "09", "10"] = "04"
    reason: str = Field(min_length=3)


class PaymentIn(BaseModel):
    document_id: str
    amount_dop: Decimal = Field(gt=0)
    method: Literal["cash", "transfer", "check", "card", "gift", "swap", "other"]
    paid_on: date | None = None
    reference: str = ""


class SupplierIn(BaseModel):
    name: str
    kind: Literal["merchant", "vendor", "airline", "broker"] = "vendor"
    country: str = "DO"
    rnc: str = ""
    doc_type: Literal["rnc", "cedula"] = "rnc"
    website: str = ""
    email: str = ""
    phone: str = ""
    default_expense_type: str = "02"
    notes: str = ""
    active: bool = True


class ExpenseIn(BaseModel):
    supplier_id: str
    ncf: str = Field(min_length=11, max_length=19)
    ncf_modified: str = ""
    issued_on: date
    paid_on: date | None = None
    expense_type: Literal["01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11"]
    services_dop: Decimal = Decimal(0)
    goods_dop: Decimal = Decimal(0)
    itbis_dop: Decimal = Decimal(0)
    itbis_withheld_dop: Decimal = Decimal(0)
    itbis_proportional_dop: Decimal = Decimal(0)
    itbis_to_cost_dop: Decimal = Decimal(0)
    isr_withholding_type: Literal["", "01", "02", "03", "04", "05", "06", "07", "08"] = ""
    isr_withheld_dop: Decimal = Decimal(0)
    isc_dop: Decimal = Decimal(0)
    other_taxes_dop: Decimal = Decimal(0)
    tip_dop: Decimal = Decimal(0)
    payment_form: Literal["01", "02", "03", "04", "05", "06", "07"] = "02"
    description: str = ""


class ReceivedEcfDecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str = Field("", max_length=250)
    create_expense: bool = True
    expense_type: Literal["01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11"] = "02"
    payment_form: Literal["01", "02", "03", "04", "05", "06", "07"] = "04"


class CompanyIn(BaseModel):
    rnc: str = ""
    legal_name: str = ""
    trade_name: str = ""
    address: str = ""
    municipio_code: str = ""
    provincia_code: str = ""
    phone: str = ""
    email: str = ""
    website: str = ""
    economic_activity: str = ""
    dgii_environment: Literal["simulator", "testecf", "certecf", "ecf"] = "simulator"
    include_ecf_in_607: bool = True
    duties_billing_indicator: Literal[0, 4] = 4
    auto_issue_on_billing: bool = False
    invoice_footer: str = ""


class CertificateIn(BaseModel):
    p12_base64: str
    password: str


class NcfRangeIn(BaseModel):
    ecf_type: Literal[31, 32, 33, 34, 41, 43, 44, 45, 46, 47]
    seq_from: int = Field(ge=1, lt=10**10)
    seq_to: int = Field(ge=1, lt=10**10)
    expires_on: date
    authorization_ref: str = ""


class FxRateIn(BaseModel):
    day: date
    usd_dop: Decimal = Field(gt=0, lt=1000)
    source: str = "manual"
