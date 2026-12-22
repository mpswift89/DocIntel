from __future__ import annotations

import warnings
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from cargamesh_common.settings import get_settings
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SAWarning
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

# SQLite (dev/test) stores NUMERIC as REAL and SQLAlchemy re-quantizes to 2 decimals on read, which is exact for
# the amounts a courier handles. Postgres (production) stores true NUMERIC.
warnings.filterwarnings("ignore", r".*does \*not\* support Decimal objects natively.*", SAWarning)

Money = Numeric(16, 2, asdecimal=True)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)  # stored as naive UTC


class Base(DeclarativeBase):
    pass


class TenantRow(Base):
    __tablename__ = "tenants"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(100), default="")
    casillero_prefix: Mapped[str] = mapped_column(String(8))
    ncf_prefix: Mapped[str] = mapped_column(String(8), default="B02")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ClientRow(Base):
    """A courier customer (casillero holder). The agents read the first block of columns; the CRM uses all."""

    __tablename__ = "clients"
    __table_args__ = (UniqueConstraint("tenant_id", "casillero"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    casillero: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(50), default="")
    cedula: Mapped[str] = mapped_column(String(20), default="")
    tier: Mapped[str] = mapped_column(String(20), default="standard")
    # --- CRM profile
    customer_type: Mapped[str] = mapped_column(String(12), default="individual")  # individual | company
    first_name: Mapped[str] = mapped_column(String(100), default="")
    last_name: Mapped[str] = mapped_column(String(100), default="")
    doc_type: Mapped[str] = mapped_column(String(12), default="cedula")  # cedula | rnc | passport
    doc_number: Mapped[str] = mapped_column(String(20), default="", index=True)
    fiscal_name: Mapped[str] = mapped_column(String(250), default="")  # razón social for E31 (crédito fiscal)
    wants_fiscal_credit: Mapped[bool] = mapped_column(Boolean, default=False)
    mobile: Mapped[str] = mapped_column(String(50), default="")
    whatsapp: Mapped[str] = mapped_column(String(50), default="")
    address_line: Mapped[str] = mapped_column(String(250), default="")
    sector: Mapped[str] = mapped_column(String(120), default="")
    city: Mapped[str] = mapped_column(String(120), default="")
    province: Mapped[str] = mapped_column(String(120), default="")
    address_reference: Mapped[str] = mapped_column(String(250), default="")
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # preferred pickup branch
    delivery_mode: Mapped[str] = mapped_column(String(12), default="pickup")  # pickup | home
    credit_limit_dop: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(12), default="active")  # active | suspended | closed
    preferred_language: Mapped[str] = mapped_column(String(5), default="es")
    marketing_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class PrealertRow(Base):
    __tablename__ = "prealerts"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.id"), index=True)
    tracking: Mapped[str] = mapped_column(String(64), index=True)
    merchant: Mapped[str] = mapped_column(String(200), default="")
    declared_value_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    invoice_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PackageRow(Base):
    __tablename__ = "packages"
    __table_args__ = (UniqueConstraint("tenant_id", "tracking"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    tracking: Mapped[str] = mapped_column(String(64), index=True)
    carrier: Mapped[str] = mapped_column(String(20), default="unknown")
    client_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    casillero: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="received_mia", index=True)
    hold_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    merchant: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    weight_lb: Mapped[float] = mapped_column(Float, default=0)
    length_in: Mapped[float | None] = mapped_column(Float, nullable=True)
    width_in: Mapped[float | None] = mapped_column(Float, nullable=True)
    height_in: Mapped[float | None] = mapped_column(Float, nullable=True)
    billable_lb: Mapped[float | None] = mapped_column(Float, nullable=True)
    declared_value_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    invoice_value_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    customs_value_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    duties_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    duties_detail: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    categories: Mapped[list[str]] = mapped_column(JSON, default=list)
    review_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    approval_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    billing_total_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    billing_invoice_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
    # --- CRM logistics
    hawb: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)  # courier guía (house AWB)
    supplier_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    purchase_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    pieces: Mapped[int] = mapped_column(Integer, default=1)
    volumetric_lb: Mapped[float | None] = mapped_column(Float, nullable=True)
    warehouse_location: Mapped[str] = mapped_column(String(32), default="")
    branch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # destination branch in RD
    manifest_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    customs_ref: Mapped[str] = mapped_column(String(64), default="")
    fiscal_document_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    delivered_to: Mapped[str] = mapped_column(String(200), default="")
    source: Mapped[str] = mapped_column(String(16), default="agent")  # agent | manual


class NoteRow(Base):
    __tablename__ = "package_notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    package_id: Mapped[str] = mapped_column(ForeignKey("packages.id"), index=True)
    author: Mapped[str] = mapped_column(String(100))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class BillingInvoiceRow(Base):
    __tablename__ = "billing_invoices"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    package_id: Mapped[str] = mapped_column(ForeignKey("packages.id"), unique=True)
    client_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    number: Mapped[str] = mapped_column(String(40))
    ncf: Mapped[str] = mapped_column(String(20))
    lines: Mapped[dict[str, Any]] = mapped_column(JSON)
    total_usd: Mapped[float] = mapped_column(Float)
    total_dop: Mapped[float] = mapped_column(Float)
    fx_dop_per_usd: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(20), default="issued")
    approval_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class RateCardRow(Base):
    __tablename__ = "rate_cards"
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)


class SequenceRow(Base):
    __tablename__ = "sequences"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0)


class IdempotencyRow(Base):
    __tablename__ = "idempotency_keys"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int] = mapped_column(Integer)
    response: Mapped[Any] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AuditRow(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(64))
    entity: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ts: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


def database_url() -> str:
    settings = get_settings()
    return settings.crm_database_url or f"sqlite:///{settings.runtime_dir / 'crm.db'}"


def make_engine(url: str | None = None):
    url = url or database_url()
    if url.startswith("sqlite"):
        kwargs: dict[str, Any] = {"connect_args": {"check_same_thread": False, "timeout": 30}}
        if url in ("sqlite://", "sqlite:///:memory:"):
            kwargs["poolclass"] = StaticPool
        engine = create_engine(url, **kwargs)
        from sqlalchemy import event

        @event.listens_for(engine, "connect")
        def _pragma(dbapi_conn, _):  # WAL = concurrent readers while the orchestrator writes
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        return engine
    return create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=20)


def make_sessionmaker(engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False)


def next_sequence(db, tenant_id: str, name: str, start: int = 0) -> int:
    """The next number of a per-tenant series (guías, manifests, casilleros…), unique under concurrency.

    One atomic statement per step: a read followed by an insert fails when two requests start a new series at once,
    which is exactly what happens on a courier's first day and on every January 1st.
    """
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    db.execute(insert(SequenceRow).values(tenant_id=tenant_id, name=name, value=start).on_conflict_do_nothing())
    return db.execute(update(SequenceRow).where(SequenceRow.tenant_id == tenant_id, SequenceRow.name == name)
                      .values(value=SequenceRow.value + 1).returning(SequenceRow.value)
                      .execution_options(synchronize_session=False)).scalar_one()


def record_audit(db, tenant_id: str, actor: str, action: str, entity: str, entity_id: str,
                 detail: dict[str, Any] | None = None) -> None:
    """Append-only audit trail shared by the agent API and the CRM API."""
    db.add(AuditRow(tenant_id=tenant_id, actor=actor, action=action, entity=entity, entity_id=entity_id,
                    detail=detail or {}))
