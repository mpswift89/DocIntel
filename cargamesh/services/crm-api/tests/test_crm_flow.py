"""The courier CRM end to end, the way staff use it from the macOS app.

Miami intake → charges → manifest → flight → DGA → branch → invoice (DGII e-CF via the simulator) → payment →
delivery → credit note → 606/607/608. Plus auth, roles, tenant isolation and the agent API living alongside.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

import httpx
import pytest
from crm_api.dgii.signing import verify
from signxml import XMLVerifier

ROOT = Path(__file__).resolve().parents[3]
DEMO = json.loads((ROOT / "data" / "seed" / "crm_demo.json").read_text())
PASSWORD = DEMO["demo_password"]


@asynccontextmanager
async def sign_in(app, email: str, password: str = PASSWORD):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://crm") as c:
        r = await c.post("/v1/auth/login", json={"email": email, "password": password, "client": "pytest"})
        assert r.status_code == 200, r.text
        c.headers["Authorization"] = f"Bearer {r.json()['token']}"
        yield c


@pytest.fixture
async def admin(crm_app):
    async with sign_in(crm_app, "admin@ruta-azul.example.com") as c:
        yield c


def ok(r: httpx.Response, code: int = 200) -> dict:
    assert r.status_code == code, f"{r.status_code}: {r.text}"
    return r.json() if r.headers.get("content-type", "").startswith("application/json") else {}


async def new_customer(c, **kw) -> dict:
    body = {"first_name": "Lucía", "last_name": "Prueba (demo)", "doc_type": "cedula", "doc_number": "00100000011",
            "email": "lucia@example.com", "mobile": "809-555-0199", "city": "Santo Domingo",
            "branch_id": "br_ruta-azul_sdq-pia", **kw}
    return ok(await c.post("/v1/crm/customers", json=body), 201)


async def receive_and_charge(c, customer: dict, tracking: str, value: float = 120.0, weight: float = 4.2) -> dict:
    pkg = ok(await c.post("/v1/crm/packages/receive", json={
        "tracking": tracking, "weight_lb": weight, "length_in": 12, "width_in": 10, "height_in": 6,
        "customer_id": customer["id"], "merchant": "Gadget Depot (demo)", "description": "Audífonos inalámbricos",
        "declared_value_usd": value}), 201)
    return ok(await c.post(f"/v1/crm/packages/{pkg['id']}/charges", json={"customs_value_usd": value}))


async def test_full_courier_cycle(admin):
    me = ok(await admin.get("/v1/auth/me"))
    assert me["role"] == "admin" and me["tenant"]["id"] == "ruta-azul" and "invoices.issue" in me["permissions"]

    cust = await new_customer(admin)
    assert cust["casillero"].startswith("RA-") and cust["stats"]["packages_total"] == 0

    # --- Miami: receive, label, charges
    pkg = await receive_and_charge(admin, cust, "1Z999AA10123456784")
    assert pkg["status"] == "ready_for_dispatch" and pkg["hawb"].startswith("RA26")
    assert [e["status"] for e in pkg["events"]] == ["received_mia", "valued", "ready_for_dispatch"]
    assert pkg["charges"]["lines"]["duties_usd"] == 0  # US$120 ≤ de minimis
    label = await admin.get(f"/v1/crm/packages/{pkg['id']}/label.pdf")
    assert label.status_code == 200 and label.content.startswith(b"%PDF")
    big = await receive_and_charge(admin, cust, "9400111899223100000011", value=480.0, weight=9.0)
    assert big["charges"]["lines"]["duties_usd"] > 0  # above de minimis: DR duties apply

    # --- manifest: MIA → SDQ → customs → branch
    m = ok(await admin.post("/v1/crm/manifests", json={"carrier": "Aerocarga Caribe (demo)", "flight_number": "AC123",
                                                        "mawb": "999-12345675"}), 201)
    added = ok(await admin.post(f"/v1/crm/manifests/{m['id']}/packages",
                                json={"package_ids": [pkg["id"], big["id"]]}))
    assert added["added"] == 2 and added["packages"] == 2
    ok(await admin.post(f"/v1/crm/manifests/{m['id']}/advance", json={"to": "arrived"}), 409)  # must depart first
    for step in ("closed", "departed", "arrived", "in_customs", "released", "distributed"):
        ok(await admin.post(f"/v1/crm/manifests/{m['id']}/advance", json={"to": step}))
    pkg = ok(await admin.get(f"/v1/crm/packages/{pkg['id']}"))
    assert pkg["status"] == "at_branch" and pkg["manifest_number"] == m["number"]
    csv = await admin.get(f"/v1/crm/manifests/{m['id']}/export.csv")
    assert pkg["hawb"] in csv.text

    # --- cannot deliver before paying
    ok(await admin.post(f"/v1/crm/packages/{pkg['id']}/deliver", json={"delivered_to": "Lucía"}), 409)

    # --- invoice (E32 under RD$250k → RFCE route), accepted by the simulated DGII
    inv = ok(await admin.post("/v1/crm/invoices", json={"customer_id": cust["id"],
                                                         "package_ids": [pkg["id"], big["id"]]}), 201)
    assert inv["ecf_type"] == 32 and inv["dgii_route"] == "rfce" and inv["status"] == "accepted", inv
    assert inv["encf"].startswith("E32") and len(inv["security_code"]) == 6
    assert "consultatimbrefc" in inv["qr_url"] and inv["balance_dop"] == inv["total_dop"]
    kinds = {ln["kind"]: ln for ln in inv["lines"]}
    assert kinds["freight"]["billing_indicator"] == 1 and kinds["duties"]["billing_indicator"] == 4
    xml = (await admin.get(f"/v1/crm/invoices/{inv['id']}/xml")).content
    valid, _, cert = verify(xml)
    assert valid
    XMLVerifier().verify(xml, x509_cert=cert)  # independent check (self-signed test cert: pinned, no CA chain)
    pdf = await admin.get(f"/v1/crm/invoices/{inv['id']}/pdf")
    assert pdf.content.startswith(b"%PDF") and len(pdf.content) > 3000

    # --- payment, then delivery
    ok(await admin.post("/v1/crm/payments", json={"document_id": inv["id"], "amount_dop": "999999", "method": "cash"}),
       422)
    paid = ok(await admin.post("/v1/crm/payments", json={"document_id": inv["id"], "amount_dop": inv["total_dop"],
                                                          "method": "card", "reference": "AUTH 123"}), 201)
    assert paid["balance_dop"] == "0.00"
    done = ok(await admin.post(f"/v1/crm/packages/{pkg['id']}/deliver", json={"delivered_to": "Lucía Prueba"}))
    assert done["status"] == "delivered" and done["events"][-1]["status"] == "delivered"

    # --- customer view: public tracking needs the casillero
    pub = ok(await admin.get("/v1/public/track", params={"tenant": "ruta-azul", "code": pkg["hawb"],
                                                         "casillero": cust["casillero"]}))
    assert pub["status"] == "delivered" and pub["events"][0]["description"].startswith("Recibido")
    ok(await admin.get("/v1/public/track", params={"tenant": "ruta-azul", "code": pkg["hawb"], "casillero": "RA-1"}),
       404)


async def test_crédito_fiscal_credit_note_and_dgii_reports(admin):
    company = await new_customer(admin, customer_type="company", name="Importadora Prueba SRL (demo)",
                                 doc_type="rnc", doc_number="900000999", fiscal_name="Importadora Prueba SRL (demo)",
                                 wants_fiscal_credit=True, payment_terms_days=30)
    pkg = await receive_and_charge(admin, company, "1Z999AA10123456785", value=900.0, weight=20)
    inv = ok(await admin.post("/v1/crm/invoices", json={"customer_id": company["id"], "package_ids": [pkg["id"]],
                                                         "payment_type": 2}), 201)
    assert inv["ecf_type"] == 31 and inv["dgii_route"] == "ecf" and inv["track_id"] and inv["status"] == "accepted"
    assert "consultatimbre?rncemisor=900000011&rnccomprador=900000999" in inv["qr_url"] and inv["due_date"]

    note = ok(await admin.post(f"/v1/crm/invoices/{inv['id']}/credit-note",
                               json={"reason": "Ajuste de peso", "code": 3, "amount_dop": "500.00"}), 201)
    assert note["ecf_type"] == 34 and note["status"] == "accepted" and note["ref_encf"] == inv["encf"]
    assert note["total_dop"] == "500.00"
    inv = ok(await admin.get(f"/v1/crm/invoices/{inv['id']}"))
    assert inv["credited_dop"] == "500.00" and len(inv["credit_notes"]) == 1

    # accepted e-CF can't be voided; a signed-but-unsent one can (→ 608)
    ok(await admin.post(f"/v1/crm/invoices/{inv['id']}/void", json={"reason": "error"}), 409)

    period = date.today().strftime("%Y%m")
    r607 = ok(await admin.get("/v1/crm/reports/607", params={"period": period}))
    encfs = {row[2]: row for row in r607["rows"]}
    assert inv["encf"] in encfs and note["encf"] in encfs
    row = encfs[inv["encf"]]
    assert row[0] == "900000999" and row[1] == "1" and row[4] == "01" and len(row) == 23
    assert encfs[note["encf"]][3] == inv["encf"]  # NCF modificado
    assert sum(float(x or 0) for x in row[16:23]) == pytest.approx(float(inv["total_dop"]))  # crédito column
    txt = await admin.get("/v1/crm/reports/607", params={"period": period, "format": "txt"})
    first = txt.text.split("\r\n")[0]
    assert first == f"607|900000011|{period}|{len(r607['rows'])}"
    assert txt.headers["content-disposition"].endswith(f'DGII_F_607_900000011_{period}.TXT"')

    vendor = ok(await admin.get("/v1/crm/suppliers", params={"kind": "airline"}))["items"][0]
    ok(await admin.post("/v1/crm/expenses", json={
        "supplier_id": vendor["id"], "ncf": "E310000004567", "issued_on": date.today().isoformat(),
        "paid_on": date.today().isoformat(), "expense_type": "02", "services_dop": "50000.00",
        "itbis_dop": "9000.00", "payment_form": "02"}), 201)
    r606 = ok(await admin.get("/v1/crm/reports/606", params={"period": period}))
    assert r606["rows"][0][:4] == [vendor["rnc"], "1", "02", "E310000004567"] and r606["rows"][0][14] == "9000.00"
    it1 = ok(await admin.get("/v1/crm/reports/itbis", params={"period": period}))
    assert it1["itbis_deductible_dop"] == "9000.00"
    aging = ok(await admin.get("/v1/crm/reports/aging"))
    assert float(aging["total_dop"]) > 0


async def test_contingency_void_and_608(admin, crm_app):
    cust = await new_customer(admin, doc_number="00100000029")
    pkg = await receive_and_charge(admin, cust, "1Z999AA10123456786")

    class Down:
        environment = "simulator"

        def send_rfce(self, *a):
            from crm_api.dgii.gateway import DgiiError
            raise DgiiError("DGII unreachable: ConnectError")

        send_ecf = send_rfce

    crm_app.state.dgii_simulator = Down()
    inv = ok(await admin.post("/v1/crm/invoices", json={"customer_id": cust["id"], "package_ids": [pkg["id"]]}), 201)
    assert inv["status"] == "signed" and "reintentará" in inv["dgii_messages"][0]["valor"]
    crm_app.state.dgii_simulator = None  # DGII is back
    retried = ok(await admin.post("/v1/crm/invoices/refresh-pending"))
    assert retried["resubmitted"] >= 1
    assert ok(await admin.get(f"/v1/crm/invoices/{inv['id']}"))["status"] == "accepted"

    # a second invoice signed while DGII is down is voided instead → its e-NCF goes to the 608
    pkg2 = await receive_and_charge(admin, cust, "1Z999AA10123456787")
    crm_app.state.dgii_simulator = Down()
    inv2 = ok(await admin.post("/v1/crm/invoices", json={"customer_id": cust["id"], "package_ids": [pkg2["id"]]}),
              201)
    voided = ok(await admin.post(f"/v1/crm/invoices/{inv2['id']}/void", json={"void_type": "04",
                                                                                "reason": "cliente canceló"}))
    assert voided["status"] == "voided"
    r608 = ok(await admin.get("/v1/crm/reports/608", params={"period": date.today().strftime("%Y%m")}))
    assert r608["rows"] == [[inv2["encf"], date.today().strftime("%Y%m%d"), "04"]]
    crm_app.state.dgii_simulator = None
    # the package is free to be invoiced again
    again = ok(await admin.post("/v1/crm/invoices", json={"customer_id": cust["id"], "package_ids": [pkg2["id"]]}),
               201)
    assert again["status"] == "accepted" and again["encf"] != inv2["encf"]


async def test_customer_pays_and_leaves_while_dgii_is_down(admin, crm_app):
    from crm_api.db import PackageRow
    from crm_api.dgii.gateway import DgiiError

    class Down:
        environment = "simulator"

        def send_rfce(self, *a):
            raise DgiiError("DGII unreachable: ConnectError")

        send_ecf = send_rfce

    cust = await new_customer(admin, doc_number="00100000094")
    pkg = await receive_and_charge(admin, cust, "1Z999AA10123456794")
    crm_app.state.dgii_simulator = Down()
    inv = ok(await admin.post("/v1/crm/invoices", json={"customer_id": cust["id"], "package_ids": [pkg["id"]]}), 201)
    with crm_app.state.sessionmaker() as db:  # skip the flight
        db.get(PackageRow, pkg["id"]).status = "at_branch"
        db.commit()
    handover = {"delivered_to": "Lucía Prueba 001-0000009-4"}
    assert (await admin.post(f"/v1/crm/packages/{pkg['id']}/deliver", json=handover)).status_code == 409  # unpaid
    paid = ok(await admin.post("/v1/crm/payments", json={"document_id": inv["id"], "method": "cash",
                                                         "amount_dop": inv["total_dop"]}), 201)
    assert paid["status"] == "signed" and paid["balance_dop"] == "0.00"
    assert ok(await admin.post(f"/v1/crm/packages/{pkg['id']}/deliver", json=handover))["status"] == "delivered"
    # money was received for it, so it cannot simply disappear
    void = await admin.post(f"/v1/crm/invoices/{inv['id']}/void", json={"void_type": "04", "reason": "error de caja"})
    assert void.status_code == 409 and "payments" in void.json()["detail"]
    crm_app.state.dgii_simulator = None
    ok(await admin.post("/v1/crm/invoices/refresh-pending"))
    final = ok(await admin.get(f"/v1/crm/invoices/{inv['id']}"))
    assert final["status"] == "accepted" and final["balance_dop"] == "0.00"


async def test_no_ncf_range_consumes_nothing(admin):
    ranges = ok(await admin.get("/v1/crm/settings/ncf-ranges"))["items"]
    for r in ranges:
        if r["ecf_type"] == 32:
            ok(await admin.post(f"/v1/crm/settings/ncf-ranges/{r['id']}/deactivate"))
    cust = await new_customer(admin, doc_number="00100000037")
    pkg = await receive_and_charge(admin, cust, "1Z999AA10123456788")
    r = await admin.post("/v1/crm/invoices", json={"customer_id": cust["id"], "package_ids": [pkg["id"]]})
    assert r.status_code == 409 and "no authorized e-NCF range" in r.json()["detail"]
    drafts = ok(await admin.get("/v1/crm/invoices", params={"customer_id": cust["id"]}))["items"]
    assert [d["encf"] for d in drafts] == [""]  # the draft exists, no e-NCF was consumed


async def test_real_dgii_environment_refuses_test_certificate(admin):
    company = ok(await admin.get("/v1/crm/settings/company"))
    r = await admin.put("/v1/crm/settings/company", json={**{k: v for k, v in company.items() if k != "certificate"},
                                                          "dgii_environment": "testecf"})
    assert r.status_code == 200  # no certificate yet: switching is allowed …
    cust = await new_customer(admin, doc_number="00100000045")
    pkg = await receive_and_charge(admin, cust, "1Z999AA10123456789")
    r = await admin.post("/v1/crm/invoices", json={"customer_id": cust["id"], "package_ids": [pkg["id"]]})
    assert r.status_code == 409 and "upload the company's DGII signing certificate" in r.json()["detail"]
    import base64

    from crm_api.dgii.signing import make_test_p12

    r = await admin.post("/v1/crm/settings/certificate",
                         json={"p12_base64": base64.b64encode(make_test_p12("x")).decode(), "password": "x"})
    assert r.status_code == 422 and "test certificate" in r.json()["detail"]  # … but a test cert is refused


async def test_roles_lockout_and_tenant_isolation(crm_app, admin):
    async with sign_in(crm_app, "miami@ruta-azul.example.com") as miami:
        assert (await miami.post("/v1/crm/invoices", json={"customer_id": "x", "package_ids": ["y"]})).status_code == 403
        assert (await miami.get("/v1/crm/reports/607", params={"period": "202612"})).status_code == 403
        assert (await miami.get("/v1/crm/packages")).status_code == 200
        r = await miami.get("/v1/crm/customers", headers={"X-Tenant-ID": "ambar-box"})
        assert r.status_code == 403  # a user can never reach another courier's data
    async with sign_in(crm_app, "caja@ruta-azul.example.com") as cashier:
        r = await cashier.post("/v1/packages", json={"tracking": "X1", "weight_lb": 1})
        assert r.status_code == 403  # the agent API is read-only for staff without packages.write
        assert (await cashier.post("/v1/crm/users", json={})).status_code in (403, 422)
    # lockout after repeated failures
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=crm_app), base_url="http://crm")
    for _ in range(5):
        assert (await c.post("/v1/auth/login", json={"email": "servicio@ruta-azul.example.com",
                                                     "password": "nope-nope-1"})).status_code == 401
    r = await c.post("/v1/auth/login", json={"email": "servicio@ruta-azul.example.com", "password": PASSWORD})
    assert r.status_code == 423
    # logout revokes the token
    ok(await admin.post("/v1/auth/logout"))
    assert (await admin.get("/v1/auth/me")).status_code == 401
    await c.aclose()


async def test_agent_api_still_works_with_service_key_and_feeds_the_crm(crm_http, admin):
    r = await crm_http.post("/v1/packages", json={"tracking": "1ZAGENT0000000001", "weight_lb": 2.5,
                                                  "client_id": "cl_ruta-azul_10001", "casillero": "RA-10001"})
    pkg = r.json()
    assert r.status_code == 200 and pkg["status"] == "received_mia"
    seen = ok(await admin.get(f"/v1/crm/packages/{pkg['id']}"))
    assert seen["hawb"] and seen["events"][0]["actor"] == "agent"
    r = await crm_http.post(f"/v1/packages/{pkg['id']}/status", json={"status": "delivered"})
    assert r.status_code == 422  # agents only move packages through the Miami steps


def test_api_doc_is_current():
    import subprocess
    import sys

    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "gen_api_doc.py"), "--check"], capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stderr
