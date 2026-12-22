"""`crm-admin`: operations for the CRM server.

    crm-admin migrate [--stamp-legacy]     apply schema migrations (release step in production)
    crm-admin create-admin --tenant ID --email E --name N    first admin of a courier (prompts for the password)
    crm-admin demo [--tenant ruta-azul]    local only: a realistic month of activity through the real API
"""

from __future__ import annotations

import argparse
import getpass
import json
import random
import sys
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

from cargamesh_common.settings import get_settings


def _engine():
    from .db import make_engine

    return make_engine()


def cmd_migrate(args) -> None:
    from alembic import command

    from .migrate import alembic_config, upgrade

    engine = _engine()
    if args.stamp_legacy:
        with engine.begin() as conn:
            cfg = alembic_config()
            cfg.attributes["connection"] = conn
            command.stamp(cfg, "0001")
        print("stamped legacy schema at 0001")
    upgrade(engine)
    print("schema is at the latest migration")


def cmd_create_admin(args) -> None:
    from .db import TenantRow, make_sessionmaker, record_audit
    from .deps import check_password_policy, hash_password
    from .migrate import upgrade
    from .models import UserRow

    engine = _engine()
    upgrade(engine)
    with make_sessionmaker(engine)() as db:
        if db.get(TenantRow, args.tenant) is None:
            sys.exit(f"unknown tenant {args.tenant!r} (onboard it first: backstage template or data/tenants/)")
        password = getpass.getpass("Password for the new admin: ")
        if password != getpass.getpass("Repeat it: "):
            sys.exit("passwords differ")
        try:
            check_password_policy(password)
        except Exception as exc:  # HTTPException from the shared policy
            sys.exit(getattr(exc, "detail", str(exc)))
        u = UserRow(id=f"usr_{uuid.uuid4().hex[:12]}", tenant_id=args.tenant, email=args.email.lower(),
                    full_name=args.name, role="admin", password_hash=hash_password(password))
        db.add(u)
        record_audit(db, args.tenant, "cli", "user.created", "user", u.id, {"email": u.email, "role": "admin"})
        db.commit()
    print(f"admin {args.email} created for {args.tenant}")


def _demo_received_ecf(c, tenant: str, company: dict) -> None:
    """Two suppliers deliver an e-CF to this company through the public receiver, exactly as a real one would."""
    from .dgii import ecf_xml as X
    from .dgii.signing import Signer, make_test_p12

    base, today = f"/ecf/{tenant}/fe", date.today()
    for rnc, name, item, amount, goods in (("101000101", "Combustibles del Este SRL (demo)", "Diésel óptimo", "18500.00", True),
                                           ("101000202", "Limpieza Total SRL (demo)", "Limpieza de oficina", "7200.00", False)):
        signer = Signer.from_p12(make_test_p12("demo", rnc), "demo")
        doc = X.Ecf(ecf_type=31, encf=X.make_encf(31, random.randrange(1, 10**9)), issue_date=today,
                    issuer=X.Issuer(rnc=rnc, legal_name=name, address="Santo Domingo"),
                    buyer=X.Buyer(doc=company["rnc"], name=company["legal_name"]), seq_expires_on=date(today.year + 1, 12, 31),
                    lines=[X.Line(item, Decimal(amount), is_service=not goods)], fx_usd=None, signed_at=datetime.now())

        def send(path: str, xml: bytes, **headers):
            r = c.post(f"{base}/{path}", files={"xml": ("doc.xml", xml, "text/xml")}, headers=headers)
            if r.status_code != 200:
                raise SystemExit(f"receiver {path} → {r.status_code}: {r.text[:300]}")
            return r

        seed = c.get(f"{base}/autenticacion/api/semilla").content
        token = send("autenticacion/api/validacioncertificado", signer.sign(seed).xml).json()["token"]
        send("recepcion/api/ecf", signer.sign(X.build_ecf(doc)).xml, Authorization=f"Bearer {token}")


def cmd_demo(args) -> None:
    """Drive the real API (in-process) like staff would: receive, manifest, fly, clear, invoice, collect."""
    if get_settings().app_env != "local":
        sys.exit("demo data is only for APP_ENV=local")
    from fastapi.testclient import TestClient

    from .main import create_app

    demo = json.loads((get_settings().seed_dir / "crm_demo.json").read_text())
    email = next(u["email"] for u in demo["tenants"][args.tenant]["users"] if u["role"] == "admin")
    rng = random.Random(7)
    with TestClient(create_app()) as c:
        token = c.post("/v1/auth/login", json={"email": email, "password": demo["demo_password"],
                                               "client": "crm-admin demo"}).json()["token"]
        c.headers["Authorization"] = f"Bearer {token}"

        def call(method: str, path: str, **kw):
            r = c.request(method, path, **kw)
            if r.status_code >= 400:
                raise SystemExit(f"{method} {path} → {r.status_code}: {r.text[:300]}")
            return r.json()

        customers = call("GET", "/v1/crm/customers", params={"limit": 500})["items"]
        merchants = call("GET", "/v1/crm/suppliers", params={"kind": "merchant"})["items"]
        goods = [("Audífonos Bluetooth", 89), ("Zapatillas deportivas", 120), ("Set de sartenes", 75),
                 ("Tablet 10 pulgadas", 260), ("Perfume 100ml", 95), ("Juguete didáctico", 35),
                 ("Libro de cocina", 28), ("Reloj inteligente", 199), ("Vitaminas", 40), ("Cartera de cuero", 150)]
        for i in range(15):  # today's intake at the Miami warehouse
            cust = rng.choice(customers)
            desc, value = rng.choice(goods)
            pkg = call("POST", "/v1/crm/packages/receive", json={
                "tracking": f"1ZDEMO{date.today():%m%d}{i:08d}", "weight_lb": round(rng.uniform(0.6, 14), 1),
                "length_in": rng.choice([8, 12, 14, 18]), "width_in": rng.choice([6, 10, 12]),
                "height_in": rng.choice([3, 6, 8]), "customer_id": cust["id"] if i % 7 else None,
                "consignee_label": "" if i % 7 else "SUITE ?? MIAMI FL", "supplier_id": rng.choice(merchants)["id"],
                "description": desc, "declared_value_usd": value, "warehouse_location": f"A-{i % 6 + 1:02d}"})
            if pkg["status"] != "on_hold":
                call("POST", f"/v1/crm/packages/{pkg['id']}/charges", json={"customs_value_usd": value})
        ready = call("GET", "/v1/crm/packages", params={"status": "ready_for_dispatch", "limit": 1000})["items"]
        ready.sort(key=lambda p: p["received_at"])
        plans = [(ready[:24], "distributed"), (ready[24:40], "departed"), (ready[40:52], None)]
        for n, (pkgs, until) in enumerate(plans):
            m = call("POST", "/v1/crm/manifests", json={"carrier": "Aerocarga Caribe (demo)",
                                                        "flight_number": f"AC{120 + n}", "mawb": f"999-{40000 + n}"})
            call("POST", f"/v1/crm/manifests/{m['id']}/packages", json={"package_ids": [p["id"] for p in pkgs]})
            if until:
                for step in ("closed", "departed", "arrived", "in_customs", "released", "distributed"):
                    call("POST", f"/v1/crm/manifests/{m['id']}/advance", json={"to": step})
                    if step == until:
                        break
        at_branch = call("GET", "/v1/crm/packages", params={"status": "at_branch", "limit": 500})["items"]
        by_customer: dict[str, list[str]] = {}
        for p in at_branch:
            by_customer.setdefault(p["customer_id"], []).append(p["id"])
        invoices = []
        for cust_id, ids in by_customer.items():
            invoices.append(call("POST", "/v1/crm/invoices", json={"customer_id": cust_id, "package_ids": ids}))
        for k, inv in enumerate(invoices):
            if k % 4 == 3:
                continue  # some customers haven't paid yet
            call("POST", "/v1/crm/payments", json={"document_id": inv["id"], "amount_dop": inv["balance_dop"],
                                                   "method": rng.choice(["cash", "card", "card", "transfer"])})
            for pid in inv["package_ids"]:
                if rng.random() < 0.7:
                    call("POST", f"/v1/crm/packages/{pid}/deliver", json={"delivered_to": "Titular (demo)"})
        if invoices:
            call("POST", f"/v1/crm/invoices/{invoices[0]['id']}/credit-note",
                 json={"reason": "Ajuste por peso volumétrico", "code": 3, "amount_dop": "150.00"})
        vendors = call("GET", "/v1/crm/suppliers", params={"kind": "airline,broker,vendor"})["items"]
        for k, v in enumerate(vendors):
            base = rng.choice([18500, 42000, 96000, 7300, 3100])
            call("POST", "/v1/crm/expenses", json={
                "supplier_id": v["id"], "ncf": f"E31{9000000000 + k + rng.randrange(1000) * 10:010d}",
                "issued_on": (date.today() - timedelta(days=k + 1)).isoformat(),
                "paid_on": (date.today() - timedelta(days=k)).isoformat(), "expense_type": v["default_expense_type"],
                "services_dop": f"{base:.2f}", "itbis_dop": f"{base * 0.18:.2f}", "payment_form": "02",
                "description": f"Servicios {v['name']}"})
        _demo_received_ecf(c, args.tenant, call("GET", "/v1/crm/settings/company"))
        dash = call("GET", "/v1/crm/dashboard")
    print(json.dumps({k: dash[k] for k in ("in_miami", "in_transit", "ready_for_pickup", "on_hold",
                                           "invoiced_month_dop", "collected_month_dop", "receivable_dop")}, indent=2))


def main() -> None:
    p = argparse.ArgumentParser(prog="crm-admin", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("migrate")
    m.add_argument("--stamp-legacy", action="store_true")
    a = sub.add_parser("create-admin")
    a.add_argument("--tenant", required=True)
    a.add_argument("--email", required=True)
    a.add_argument("--name", required=True)
    d = sub.add_parser("demo")
    d.add_argument("--tenant", default="ruta-azul")
    args = p.parse_args()
    {"migrate": cmd_migrate, "create-admin": cmd_create_admin, "demo": cmd_demo}[args.cmd](args)


if __name__ == "__main__":
    main()
