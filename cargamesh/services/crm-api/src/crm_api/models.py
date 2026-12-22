"""CRM tables beyond what the CargaMesh agents need: users, logistics, DGII fiscal documents and accounting.

All rows are tenant-scoped (one tenant = one courier company). Money is NUMERIC(16,2) in DOP unless the column
name says `_usd`. See docs/crm/DATA_MODEL.md for the field-by-field description.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, Money, now

ZERO = Decimal("0.00")


# ------------------------------------------------------------------------------------------------ people
class UserRow(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("tenant_id", "email"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    email: Mapped[str] = mapped_column(String(200), index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(32))  # see auth.ROLES
    password_hash: Mapped[str] = mapped_column(String(300))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class SessionRow(Base):
    """Opaque bearer sessions: only the SHA-256 of the token is stored, so a DB leak exposes no usable tokens."""

    __tablename__ = "user_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    client: Mapped[str] = mapped_column(String(200), default="")


class BranchRow(Base):
    __tablename__ = "branches"
    __table_args__ = (UniqueConstraint("tenant_id", "code"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(16), default="branch")  # warehouse_mia | branch
    address: Mapped[str] = mapped_column(String(250), default="")
    city: Mapped[str] = mapped_column(String(120), default="")
    province: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(50), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class SupplierRow(Base):
    """Online merchants packages come from (Amazon, Shein, …) and vendors the courier buys from (606)."""

    __tablename__ = "suppliers"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16), default="merchant")  # merchant | vendor | airline | broker
    country: Mapped[str] = mapped_column(String(2), default="US")
    rnc: Mapped[str] = mapped_column(String(11), default="")  # DR vendors only (606)
    doc_type: Mapped[str] = mapped_column(String(8), default="rnc")  # rnc | cedula
    website: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(50), default="")
    default_expense_type: Mapped[str] = mapped_column(String(2), default="02")  # 606 Tipo Bienes y Servicios
    notes: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


# --------------------------------------------------------------------------------------------- logistics
class TrackingEventRow(Base):
    __tablename__ = "tracking_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    package_id: Mapped[str] = mapped_column(ForeignKey("packages.id"), index=True)
    status: Mapped[str] = mapped_column(String(32))
    location: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(String(500), default="")
    actor: Mapped[str] = mapped_column(String(120), default="system")
    public: Mapped[bool] = mapped_column(Boolean, default=True)  # shown to the customer
    ts: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class ManifestRow(Base):
    """One consolidated shipment Miami → RD (master air waybill on a flight, or an ocean container)."""

    __tablename__ = "manifests"
    __table_args__ = (UniqueConstraint("tenant_id", "number"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    number: Mapped[str] = mapped_column(String(32))
    mode: Mapped[str] = mapped_column(String(8), default="air")  # air | ocean
    mawb: Mapped[str] = mapped_column(String(32), default="")
    carrier: Mapped[str] = mapped_column(String(120), default="")  # airline / shipping line
    flight_number: Mapped[str] = mapped_column(String(32), default="")
    origin: Mapped[str] = mapped_column(String(8), default="MIA")
    destination: Mapped[str] = mapped_column(String(8), default="SDQ")
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    departure_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    arrival_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


# ---------------------------------------------------------------------------------------- fiscal (DGII)
class CompanyRow(Base):
    """The courier's fiscal identity and e-CF configuration (one per tenant)."""

    __tablename__ = "company_profiles"
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    rnc: Mapped[str] = mapped_column(String(11), default="")
    legal_name: Mapped[str] = mapped_column(String(150), default="")
    trade_name: Mapped[str] = mapped_column(String(150), default="")
    address: Mapped[str] = mapped_column(String(100), default="")
    municipio_code: Mapped[str] = mapped_column(String(6), default="")
    provincia_code: Mapped[str] = mapped_column(String(6), default="")
    phone: Mapped[str] = mapped_column(String(12), default="")
    email: Mapped[str] = mapped_column(String(80), default="")
    website: Mapped[str] = mapped_column(String(50), default="")
    economic_activity: Mapped[str] = mapped_column(String(100), default="")
    # simulator = the built-in DGII simulator; testecf / certecf / ecf = the real DGII environments
    dgii_environment: Mapped[str] = mapped_column(String(10), default="simulator")
    # The signing certificate (.p12) and its password, encrypted with CRM_DATA_KEY (see crm_api.vault)
    cert_p12_enc: Mapped[str] = mapped_column(Text, default="")
    cert_password_enc: Mapped[str] = mapped_column(Text, default="")
    cert_subject: Mapped[str] = mapped_column(String(300), default="")
    cert_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    include_ecf_in_607: Mapped[bool] = mapped_column(Boolean, default=True)
    duties_billing_indicator: Mapped[int] = mapped_column(Integer, default=4)  # 4 exento | 0 no facturable
    auto_issue_on_billing: Mapped[bool] = mapped_column(Boolean, default=False)
    invoice_footer: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class NcfRangeRow(Base):
    """An e-NCF sequence range authorized by DGII (Oficina Virtual → Solicitud de secuencias)."""

    __tablename__ = "ncf_ranges"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    ecf_type: Mapped[int] = mapped_column(Integer)  # 31, 32, 34, …
    seq_from: Mapped[int] = mapped_column(Integer)
    seq_to: Mapped[int] = mapped_column(Integer)
    next_seq: Mapped[int] = mapped_column(Integer)
    expires_on: Mapped[date] = mapped_column(Date)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    authorization_ref: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class FxRateRow(Base):
    __tablename__ = "fx_rates"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    usd_dop: Mapped[Decimal] = mapped_column(Money)
    source: Mapped[str] = mapped_column(String(60), default="manual")


class FiscalDocumentRow(Base):
    """An e-CF the courier issued (E31 crédito fiscal, E32 consumo, E34 nota de crédito)."""

    __tablename__ = "fiscal_documents"
    __table_args__ = (UniqueConstraint("tenant_id", "encf"), UniqueConstraint("tenant_id", "number"))
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    number: Mapped[str] = mapped_column(String(32))  # internal invoice number, e.g. RA-F-2026-000012
    ecf_type: Mapped[int] = mapped_column(Integer, index=True)
    encf: Mapped[str] = mapped_column(String(13), index=True)
    seq_expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    customer_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    buyer_doc_type: Mapped[str] = mapped_column(String(12), default="")  # rnc | cedula | passport | ""
    buyer_doc: Mapped[str] = mapped_column(String(20), default="")
    buyer_name: Mapped[str] = mapped_column(String(250), default="")
    buyer_email: Mapped[str] = mapped_column(String(200), default="")
    issue_date: Mapped[date] = mapped_column(Date, index=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    payment_type: Mapped[int] = mapped_column(Integer, default=1)  # 1 contado · 2 crédito · 3 gratuito
    income_type: Mapped[str] = mapped_column(String(2), default="01")
    fx_usd_dop: Mapped[Decimal] = mapped_column(Money)
    taxed_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)  # MontoGravadoTotal (ITBIS1 18%)
    exempt_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    non_billable_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    itbis_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    total_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    total_usd: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    paid_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    credited_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    # draft → signed → sent → accepted | accepted_conditional | rejected ; voided (608 / ANECF)
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    dgii_route: Mapped[str] = mapped_column(String(8), default="ecf")  # ecf (recepción) | rfce (resumen consumo)
    dgii_environment: Mapped[str] = mapped_column(String(10), default="simulator")
    track_id: Mapped[str] = mapped_column(String(64), default="")
    dgii_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dgii_messages: Mapped[list[Any]] = mapped_column(JSON, default=list)
    sequence_consumed: Mapped[bool] = mapped_column(Boolean, default=True)
    security_code: Mapped[str] = mapped_column(String(6), default="")
    signed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    signed_xml: Mapped[str] = mapped_column(Text, default="")
    rfce_xml: Mapped[str] = mapped_column(Text, default="")
    qr_url: Mapped[str] = mapped_column(String(500), default="")
    # E34 reference to the modified document
    ref_document_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ref_encf: Mapped[str] = mapped_column(String(19), default="")
    ref_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    ref_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ref_reason: Mapped[str] = mapped_column(String(90), default="")
    # Delivery to the customer's own e-CF receiver: "" (not sent) | received | refused: <motivo>
    buyer_receipt: Mapped[str] = mapped_column(String(80), default="", server_default="")
    buyer_arecf_xml: Mapped[str] = mapped_column(Text, default="", server_default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class ReceivedEcfRow(Base):
    """An e-CF a supplier delivered to this company's receiver (crm_api.receiver)."""

    __tablename__ = "received_ecf"
    __table_args__ = (UniqueConstraint("tenant_id", "issuer_rnc", "encf"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    issuer_rnc: Mapped[str] = mapped_column(String(11), index=True)
    issuer_name: Mapped[str] = mapped_column(String(150), default="")
    ecf_type: Mapped[int] = mapped_column(Integer)
    encf: Mapped[str] = mapped_column(String(13))
    ncf_modified: Mapped[str] = mapped_column(String(19), default="")
    issue_date: Mapped[date] = mapped_column(Date, index=True)
    services_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    goods_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    itbis_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    isc_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    total_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    lines: Mapped[list[Any]] = mapped_column(JSON, default=list)
    xml: Mapped[str] = mapped_column(Text)
    arecf_xml: Mapped[str] = mapped_column(Text, default="")
    signer_subject: Mapped[str] = mapped_column(String(300), default="")
    trust_note: Mapped[str] = mapped_column(String(200), default="")
    dgii_environment: Mapped[str] = mapped_column(String(10), default="simulator")
    status: Mapped[str] = mapped_column(String(16), default="received", index=True)  # received | approved | rejected
    reject_reason: Mapped[str] = mapped_column(String(250), default="")
    decided_by: Mapped[str] = mapped_column(String(120), default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    acecf_xml: Mapped[str] = mapped_column(Text, default="")
    acecf_sent_dgii: Mapped[bool] = mapped_column(Boolean, default=False)
    acecf_sent_issuer: Mapped[bool] = mapped_column(Boolean, default=False)
    delivery_error: Mapped[str] = mapped_column(String(300), default="")
    expense_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class CommercialApprovalRow(Base):
    """A customer's answer (ACECF) to an e-CF this company issued."""

    __tablename__ = "commercial_approvals"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("fiscal_documents.id"), unique=True)
    buyer_rnc: Mapped[str] = mapped_column(String(11))
    approved: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str] = mapped_column(String(250), default="")
    xml: Mapped[str] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class FiscalLineRow(Base):
    __tablename__ = "fiscal_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("fiscal_documents.id"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    package_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # freight | fuel | handling | insurance | duties | delivery | other
    description: Mapped[str] = mapped_column(String(80))
    is_service: Mapped[bool] = mapped_column(Boolean, default=True)
    billing_indicator: Mapped[int] = mapped_column(Integer, default=1)  # 0 no fact. · 1 ITBIS 18% · 4 exento
    quantity: Mapped[Decimal] = mapped_column(Money, default=Decimal("1.00"))
    unit_price_dop: Mapped[Decimal] = mapped_column(Money)
    amount_dop: Mapped[Decimal] = mapped_column(Money)
    itbis_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    amount_usd: Mapped[Decimal] = mapped_column(Money, default=ZERO)


class PaymentRow(Base):
    __tablename__ = "payments"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("fiscal_documents.id"), index=True)
    customer_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    paid_on: Mapped[date] = mapped_column(Date, index=True)
    method: Mapped[str] = mapped_column(String(16))  # cash | transfer | card | credit | gift | swap | other
    amount_dop: Mapped[Decimal] = mapped_column(Money)
    reference: Mapped[str] = mapped_column(String(120), default="")
    received_by: Mapped[str] = mapped_column(String(120), default="")
    voided: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ExpenseRow(Base):
    """A purchase backed by a supplier's NCF / e-NCF: the source of the 606."""

    __tablename__ = "expenses"
    __table_args__ = (UniqueConstraint("tenant_id", "supplier_id", "ncf"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    ncf: Mapped[str] = mapped_column(String(19))
    ncf_modified: Mapped[str] = mapped_column(String(19), default="")
    issued_on: Mapped[date] = mapped_column(Date, index=True)
    paid_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    expense_type: Mapped[str] = mapped_column(String(2))  # 606 Tipo Bienes y Servicios 01–11
    services_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    goods_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    itbis_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    itbis_withheld_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    itbis_proportional_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    itbis_to_cost_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    isr_withholding_type: Mapped[str] = mapped_column(String(2), default="")
    isr_withheld_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    isc_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    other_taxes_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    tip_dop: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    payment_form: Mapped[str] = mapped_column(String(2), default="02")  # 606 Forma de Pago 01–07
    description: Mapped[str] = mapped_column(String(250), default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class VoidedNcfRow(Base):
    """e-NCFs voided before use or after rejection: the source of the 608 and of ANECF requests."""

    __tablename__ = "voided_ncfs"
    __table_args__ = (UniqueConstraint("tenant_id", "encf"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    encf: Mapped[str] = mapped_column(String(13))
    voided_on: Mapped[date] = mapped_column(Date, index=True)
    void_type: Mapped[str] = mapped_column(String(2))  # 608 Tipo de anulación 01–10
    reason: Mapped[str] = mapped_column(String(250), default="")
    document_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    anecf_xml: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
