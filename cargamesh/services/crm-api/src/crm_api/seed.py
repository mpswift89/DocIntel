"""Load synthetic seed data (data/seed/*.json) into the CRM database."""

from __future__ import annotations

import json
import os
import random
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from cargamesh_common.pricing import quote_billing
from cargamesh_common.rules import load_rate_cards, load_tenants
from cargamesh_common.settings import get_settings
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .db import (
    AuditRow,
    BillingInvoiceRow,
    ClientRow,
    IdempotencyRow,
    NoteRow,
    PackageRow,
    PrealertRow,
    RateCardRow,
    SequenceRow,
    TenantRow,
)
from .deps import hash_password
from .models import (
    BranchRow,
    CompanyRow,
    ExpenseRow,
    FiscalDocumentRow,
    FiscalLineRow,
    FxRateRow,
    ManifestRow,
    NcfRangeRow,
    PaymentRow,
    SessionRow,
    SupplierRow,
    TrackingEventRow,
    UserRow,
    VoidedNcfRow,
)


def _load(name: str) -> list[dict]:
    path: Path = get_settings().seed_dir / name
    return json.loads(path.read_text("utf-8")) if path.exists() else []


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


def wipe(db: Session) -> None:
    for model in (PaymentRow, FiscalLineRow, FiscalDocumentRow, VoidedNcfRow, ExpenseRow, SupplierRow,
                  TrackingEventRow, ManifestRow, NcfRangeRow, FxRateRow, CompanyRow, SessionRow, UserRow, BranchRow,
                  AuditRow, IdempotencyRow, SequenceRow, BillingInvoiceRow, NoteRow, PackageRow, PrealertRow,
                  ClientRow, RateCardRow, TenantRow):
        db.execute(delete(model))
    db.commit()


def sync_tenants(db: Session) -> int:
    """Upsert tenants + rate cards from config (seed file + onboarded tenant packs); safe on every start."""
    added = 0
    for t in load_tenants():
        row = db.get(TenantRow, t.id)
        if row is None:
            db.add(TenantRow(**t.model_dump()))
            added += 1
        else:
            for k, v in t.model_dump().items():
                setattr(row, k, v)
    db.flush()
    for tenant_id, card in load_rate_cards().items():
        row = db.get(RateCardRow, tenant_id)
        if row is None:
            db.add(RateCardRow(tenant_id=tenant_id, data=card.model_dump()))
        else:
            row.data = card.model_dump()
    db.commit()
    return added


def seed(db: Session, *, force: bool = False) -> dict[str, int]:
    if get_settings().app_env != "local":  # a real installation starts empty: tenants and rate cards only
        return {"tenants_added": sync_tenants(db)}
    if not force and db.scalar(select(TenantRow.id).limit(1)):
        return {"skipped": 1, "tenants_added": sync_tenants(db)}
    if force:
        wipe(db)
    counts = {}
    sync_tenants(db)
    tenants = load_tenants()
    clients = _load("clients.json")
    db.add_all([ClientRow(**c) for c in clients])
    db.flush()
    prealerts = _load("prealerts.json")
    for p in prealerts:
        db.add(PrealertRow(**{**p, "created_at": _dt(p.get("created_at")) or None}))
    history = _load("packages_history.json")
    for p in history:
        db.add(PackageRow(**{**p, "received_at": _dt(p["received_at"]), "updated_at": _dt(p["received_at"])}))
    db.commit()
    counts.update(tenants=len(tenants), clients=len(clients), prealerts=len(prealerts), packages=len(history))
    counts.update(seed_crm_demo(db))
    return counts


def seed_crm_demo(db: Session) -> dict[str, int]:
    """Local-only CRM layer: company profiles, branches, staff, vendors, e-NCF ranges, FX, richer customers."""
    path = get_settings().seed_dir / "crm_demo.json"
    if not path.exists():
        return {}
    demo = json.loads(path.read_text("utf-8"))
    password = os.environ.get("CRM_DEMO_PASSWORD") or demo["demo_password"]
    pw_hash = hash_password(password)  # one scrypt for all demo users keeps start-up fast
    rng = random.Random(2026)
    users = 0
    for tenant_id, conf in demo["tenants"].items():
        if db.get(TenantRow, tenant_id) is None:
            continue
        db.merge(CompanyRow(tenant_id=tenant_id, **conf["company"]))
        branch_ids = []
        for b in conf["branches"]:
            bid = f"br_{tenant_id}_{b['code'].lower()}"
            db.merge(BranchRow(id=bid, tenant_id=tenant_id, **b))
            if b["kind"] == "branch":
                branch_ids.append((bid, b["city"], b.get("province", "")))
        for u in conf["users"]:
            db.merge(UserRow(id=f"usr_{tenant_id}_{u['role']}", tenant_id=tenant_id, password_hash=pw_hash, **u))
            users += 1
        for r in demo["ncf_ranges"]:
            db.merge(NcfRangeRow(id=f"rng_{tenant_id}_{r['ecf_type']}", tenant_id=tenant_id, next_seq=r["seq_from"],
                                 **{**r, "expires_on": date.fromisoformat(r["expires_on"])}))
        for days in range(0, 45):
            db.merge(FxRateRow(tenant_id=tenant_id, day=date.today() - timedelta(days=days),
                               usd_dop=Decimal(demo["fx_usd_dop"]), source="demo"))
        for v in demo["vendors"]:
            db.merge(SupplierRow(id=f"sup_{tenant_id}_{v['rnc']}", tenant_id=tenant_id, country="DO", **v))
        merchants = {m for (m,) in db.execute(select(PrealertRow.merchant).where(PrealertRow.tenant_id == tenant_id))}
        for i, name in enumerate(sorted(m for m in merchants if m)):
            db.merge(SupplierRow(id=f"sup_{tenant_id}_m{i:02d}", tenant_id=tenant_id, name=name, kind="merchant",
                                 country="US", default_expense_type="09"))
        for c in db.scalars(select(ClientRow).where(ClientRow.tenant_id == tenant_id)):
            first, _, last = c.name.partition(" ")
            bid, city, province = branch_ids[rng.randrange(len(branch_ids))] if branch_ids else (None, "", "")
            c.first_name, c.last_name = first, last
            c.doc_type, c.doc_number = "cedula", "".join(ch for ch in c.cedula if ch.isdigit())
            c.mobile, c.branch_id, c.city, c.province = c.phone, bid, city, province
            c.delivery_mode = "home" if rng.random() < 0.25 else "pickup"
            if rng.random() < 0.06:  # a few small businesses that ask for crédito fiscal (E31)
                c.customer_type, c.doc_type = "company", "rnc"
                c.doc_number = f"9{rng.randrange(10**7, 10**8)}"
                c.fiscal_name = f"{last or first} Comercial SRL (demo)"
                c.wants_fiscal_credit, c.payment_terms_days = True, 30
        card = load_rate_cards().get(tenant_id)
        hist = db.scalars(select(PackageRow).where(PackageRow.tenant_id == tenant_id, PackageRow.hawb.is_(None))
                          .order_by(PackageRow.received_at))
        for n, p in enumerate(hist, 1):
            p.hawb = f"{conf['company']['trade_name'][:2].upper()}{p.received_at.year % 100:02d}H{n:06d}"
            p.source = "agent"
            if p.client_id and (client := db.get(ClientRow, p.client_id)):
                p.branch_id = client.branch_id
            if card and p.billing_invoice_id is None and p.customs_value_usd is not None:
                q = quote_billing(card, weight_lb=p.weight_lb, length_in=p.length_in, width_in=p.width_in,
                                  height_in=p.height_in, customs_value_usd=p.customs_value_usd,
                                  duties_usd=p.duties_usd or 0)
                sheet = BillingInvoiceRow(id=f"inv_hist_{p.id[-16:]}", tenant_id=tenant_id, package_id=p.id,
                                          client_id=p.client_id, number=f"H-{p.id[-8:]}", ncf="",
                                          lines=q.model_dump(mode="json"), total_usd=q.total_usd,
                                          total_dop=q.total_dop, fx_dop_per_usd=q.fx_dop_per_usd)
                db.add(sheet)
                p.billing_invoice_id, p.billing_total_usd, p.billable_lb = sheet.id, q.total_usd, q.billable_lb
            db.add(TrackingEventRow(tenant_id=tenant_id, package_id=p.id, status="received_mia",
                                    location="Miami, FL", description="Recibido en nuestro almacén de Miami",
                                    actor="agent", ts=p.received_at))
            db.add(TrackingEventRow(tenant_id=tenant_id, package_id=p.id, status="ready_for_dispatch",
                                    location="Miami, FL", description="Listo para enviar a República Dominicana",
                                    actor="agent", ts=p.received_at + timedelta(minutes=3)))
    db.commit()
    return {"demo_users": users}


def create_schema(engine) -> None:
    """Bring the schema to the latest migration (Alembic). CRM_AUTO_MIGRATE=false leaves it to a release job."""
    from .migrate import LegacySchemaError, upgrade

    if not get_settings().crm_auto_migrate:
        return
    try:
        upgrade(engine)
    except LegacySchemaError:
        path = _local_sqlite_path(engine)
        if path is None:
            raise  # never touch a Postgres or non-local database: an operator must decide
        backup = path.with_name(f"{path.name}.pre-migrations-{datetime.now():%Y%m%d-%H%M%S}.bak")
        engine.dispose()
        for suffix in ("", "-wal", "-shm"):
            if (src := path.with_name(path.name + suffix)).exists():
                src.rename(backup.with_name(backup.name + suffix))
        import logging

        logging.getLogger("crm-api").warning("local database predates migrations: moved to %s; starting fresh", backup)
        upgrade(engine)


def _local_sqlite_path(engine) -> Path | None:
    """The SQLite file of a local-development server, else None."""
    if get_settings().app_env != "local" or engine.dialect.name != "sqlite" or not engine.url.database:
        return None
    if engine.url.database == ":memory:":
        return None
    return Path(engine.url.database)
