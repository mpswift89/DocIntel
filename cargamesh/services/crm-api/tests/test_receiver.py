"""The e-CF receiver, the way another electronic issuer calls it, plus the staff decision and the 606."""

from __future__ import annotations

import datetime as dt
from datetime import date, datetime
from decimal import Decimal

import httpx
import pytest
from crm_api import receiver, trust
from crm_api.dgii import b2b_xml as B
from crm_api.dgii import ecf_xml as X
from crm_api.dgii import schemas
from crm_api.dgii.gateway import DgiiError, DgiiSimulator, HttpDgiiGateway, public_https_only
from crm_api.dgii.signing import Signer, make_test_p12, verify
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from lxml import etree
from test_crm_flow import new_customer, ok, receive_and_charge, sign_in

FE = "/ecf/ruta-azul/fe"
SUPPLIER = X.Issuer(rnc="101010101", legal_name="Combustibles del Este SRL (demo)", address="Av. Duarte 1")


@pytest.fixture(scope="module")
def supplier() -> Signer:
    return Signer.from_p12(make_test_p12("pw", SUPPLIER.rnc), "pw")


@pytest.fixture
async def admin(crm_app):
    async with sign_in(crm_app, "admin@ruta-azul.example.com") as c:
        yield c


@pytest.fixture
async def outside(crm_app):
    """Another company's server: no CRM session."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=crm_app), base_url="http://crm") as c:
        yield c


async def our_rnc(admin) -> str:
    return ok(await admin.get("/v1/crm/settings/company"))["rnc"]


def purchase(buyer_rnc: str, seq: int = 1) -> X.Ecf:
    return X.Ecf(ecf_type=31, encf=X.make_encf(31, seq), issue_date=date(2026, 12, 20), issuer=SUPPLIER,
                 buyer=X.Buyer(doc=buyer_rnc, name="Ruta Azul Courier SRL (demo)"), seq_expires_on=date(2027, 12, 31),
                 fx_usd=Decimal("60.50"), signed_at=datetime(2026, 12, 20, 9, 0),
                 lines=[X.Line("Diésel", Decimal("1000.00"), is_service=False), X.Line("Entrega", Decimal("200.00"))])


def upload(xml: bytes, field: str = "xml") -> dict:
    return {"files": {field: ("doc.xml", xml, "text/xml")}}


async def bearer(c, signer: Signer) -> dict[str, str]:
    seed = await c.get(f"{FE}/autenticacion/api/semilla")
    assert seed.status_code == 200
    signed = signer.sign(seed.content).xml
    assert schemas.errors(etree.fromstring(signed)) == []
    body = ok(await c.post(f"{FE}/autenticacion/api/validacioncertificado", **upload(signed)))
    assert set(body) == {"token", "expira", "expedido"}
    return {"Authorization": f"bearer {body['token']}"}


async def send(c, auth, xml: bytes) -> str | None:
    """Returns the motivo of the ARECF (None = received) after checking the ARECF itself."""
    r = await c.post(f"{FE}/recepcion/api/ecf", headers=auth, **upload(xml))
    assert r.status_code == 200, r.text
    root = etree.fromstring(r.content)
    assert schemas.errors(root) == [] and verify(r.content)[0]
    motivo = root.findtext("DetalleAcusedeRecibo/CodigoMotivoNoRecibido")
    assert root.findtext("DetalleAcusedeRecibo/Estado") == ("0" if motivo is None else "1")
    return motivo


async def test_supplier_invoice_becomes_a_606_expense(admin, outside, supplier):
    auth = await bearer(outside, supplier)
    xml = supplier.sign(X.build_ecf(purchase(await our_rnc(admin)))).xml
    assert await send(outside, auth, xml) is None
    listing = ok(await admin.get("/v1/crm/received-ecf"))
    assert listing["pending"] == 1
    row = listing["items"][0]
    assert (row["goods_dop"], row["services_dop"], row["itbis_dop"], row["total_dop"]) == \
        ("1000.00", "200.00", "216.00", "1416.00")
    done = ok(await admin.post(f"/v1/crm/received-ecf/{row['id']}/decision",
                               json={"decision": "approve", "expense_type": "02", "payment_form": "04"}))
    assert done["status"] == "approved" and done["sent_to_dgii"] and done["sent_to_supplier"]
    full = ok(await admin.get(f"/v1/crm/received-ecf/{row['id']}"))
    acecf = etree.fromstring(full["acecf_xml"].encode())
    assert schemas.errors(acecf) == [] and acecf.findtext("DetalleAprobacionComercial/Estado") == "1"
    exp = ok(await admin.get("/v1/crm/expenses", params={"period": "202612"}))["items"]
    mine = [e for e in exp if e["ncf"] == "E310000000001" and e["id"] == done["expense_id"]]
    assert mine and mine[0]["goods_dop"] == "1000.00" and mine[0]["supplier_name"] == SUPPLIER.legal_name
    again = await admin.post(f"/v1/crm/received-ecf/{row['id']}/decision", json={"decision": "approve"})
    assert again.status_code == 409


async def test_refusals_carry_the_official_reason(admin, outside, supplier):
    auth, rnc = await bearer(outside, supplier), await our_rnc(admin)
    good = supplier.sign(X.build_ecf(purchase(rnc, 2))).xml
    assert await send(outside, auth, supplier.sign(X.build_ecf(purchase("131999999", 3))).xml) == "4"
    assert await send(outside, auth, good.replace(b"Entrega", b"Entrego")) == "2"  # altered after signing
    odd = X.build_ecf(purchase(rnc, 4))
    odd.find("Encabezado/Totales/MontoTotal").text = "abc"
    assert await send(outside, auth, supplier.sign(odd).xml) == "1"
    assert await send(outside, auth, good) is None
    assert await send(outside, auth, good) == "3"  # delivered twice
    assert ok(await admin.get("/v1/crm/received-ecf"))["pending"] == 1


async def test_rejecting_needs_a_reason_and_creates_no_expense(admin, outside, supplier):
    auth = await bearer(outside, supplier)
    await send(outside, auth, supplier.sign(X.build_ecf(purchase(await our_rnc(admin), 5))).xml)
    row = ok(await admin.get("/v1/crm/received-ecf"))["items"][0]
    url = f"/v1/crm/received-ecf/{row['id']}/decision"
    assert (await admin.post(url, json={"decision": "reject"})).status_code == 422
    done = ok(await admin.post(url, json={"decision": "reject", "reason": "Precio distinto al acordado"}))
    assert done["status"] == "rejected" and done["expense_id"] is None


async def test_receiver_is_closed_to_strangers(crm_app, outside, supplier):
    assert (await outside.post(f"{FE}/recepcion/api/ecf", **upload(b"<ECF/>"))).status_code == 401
    seed = (await outside.get(f"{FE}/autenticacion/api/semilla")).content
    signed = supplier.sign(seed).xml
    path = f"{FE}/autenticacion/api/validacioncertificado"
    token = ok(await outside.post(path, **upload(signed)))["token"]
    assert (await outside.post(path, **upload(signed))).status_code == 401  # a seed works once
    assert (await outside.post(path, **upload(seed))).status_code == 401  # unsigned
    forged = supplier.sign(b"<SemillaModel><valor>MTcwLmFiYy5kZWY=</valor><fecha>2026-12-22T00:00:00</fecha></SemillaModel>")
    assert (await outside.post(path, **upload(forged.xml))).status_code == 401
    other = {"Authorization": f"Bearer {token}"}
    r = await outside.post("/ecf/ambar-box/fe/recepcion/api/ecf", headers=other, **upload(b"<ECF/>"))
    assert r.status_code == 401  # a token belongs to one company
    assert (await outside.get("/ecf/nobody/fe/autenticacion/api/semilla")).status_code == 404
    assert (await outside.get("/v1/crm/received-ecf", headers=other)).status_code == 401  # and never opens the CRM


async def test_paths_and_fields_ignore_case_and_xml_answers(outside, supplier):
    seed = await outside.get("/ecf/ruta-azul/FE/Autenticacion/API/Semilla".replace("FE", "fe"))
    r = await outside.post(f"{FE}/Autenticacion/Api/ValidacionCertificado", headers={"Accept": "application/xml"},
                           **upload(supplier.sign(seed.content).xml, "XML"))
    assert r.status_code == 200 and etree.fromstring(r.content).findtext("token")


@pytest.mark.parametrize("xml", [
    b'<!DOCTYPE x [<!ENTITY a SYSTEM "file:///etc/passwd">]><ECF>&a;</ECF>',
    b"<ECF><a><Signature xmlns='http://www.w3.org/2000/09/xmldsig#'/></a></ECF>",
    b"not xml", b""])
def test_hostile_xml_is_refused(xml):
    with pytest.raises(B.BadXml):
        B.safe_parse(xml)


async def test_customer_approval_and_delivery_show_on_the_invoice(admin, outside, supplier):
    cust = await new_customer(admin, customer_type="company", doc_type="rnc", doc_number="101010101",
                              name="Importadora Caribe SRL (demo)", fiscal_name="Importadora Caribe SRL (demo)")
    pkg = await receive_and_charge(admin, cust, "1Z999AA10123456784")
    inv = ok(await admin.post("/v1/crm/invoices", json={"customer_id": cust["id"], "package_ids": [pkg["id"]], "ecf_type": 31,
                                                       "issue_now": False}), 201)
    assert (await admin.post(f"/v1/crm/invoices/{inv['id']}/deliver")).status_code == 409  # not accepted by DGII yet
    inv = ok(await admin.post(f"/v1/crm/invoices/{inv['id']}/issue"))
    assert inv["ecf_type"] == 31 and inv["commercial_approval"] is None
    assert ok(await admin.post(f"/v1/crm/invoices/{inv['id']}/deliver"))["buyer_receipt"] == "received"
    acecf = lambda total: supplier.sign(B.build_acecf(  # noqa: E731
        rnc, inv["encf"], date.fromisoformat(inv["issue_date"]), Decimal(total), "101010101",
        datetime(2026, 12, 21, 8, 0), approve=False, reason="No recibido")).xml
    rnc, auth = await our_rnc(admin), await bearer(outside, supplier)
    path = f"{FE}/aprobacioncomercial/api/ecf"
    assert (await outside.post(path, headers=auth, **upload(acecf("1.00")))).status_code == 400  # another amount
    assert ok(await outside.post(path, headers=auth, **upload(acecf(inv["total_dop"]))))["codigo"] == 1
    shown = ok(await admin.get(f"/v1/crm/invoices/{inv['id']}"))["commercial_approval"]
    assert shown["approved"] is False and shown["reason"] == "No recibido"


async def test_failed_delivery_can_be_sent_again(crm_app, admin, outside, supplier, monkeypatch):
    def down(*_):
        raise DgiiError("DGII unreachable: ConnectError")

    auth = await bearer(outside, supplier)
    await send(outside, auth, supplier.sign(X.build_ecf(purchase(await our_rnc(admin), 6))).xml)
    row = ok(await admin.get("/v1/crm/received-ecf"))["items"][0]
    with monkeypatch.context() as m:
        m.setattr(DgiiSimulator, "send_acecf", down)
        r = ok(await admin.post(f"/v1/crm/received-ecf/{row['id']}/decision", json={"decision": "approve"}))
    assert r["status"] == "approved" and not r["sent_to_dgii"] and "unreachable" in r["delivery_error"]
    r = ok(await admin.post(f"/v1/crm/received-ecf/{row['id']}/resend"))
    assert r["sent_to_dgii"] and r["delivery_error"] == ""


async def test_roles(crm_app):
    async with sign_in(crm_app, "caja@ruta-azul.example.com") as cashier:
        assert (await cashier.get("/v1/crm/received-ecf")).status_code == 200
        r = await cashier.post("/v1/crm/received-ecf/rcv_x/decision", json={"decision": "approve"})
        assert r.status_code == 403


# ------------------------------------------------------------------------------------------------ trust and network
def _ca_and_leaf():
    now = dt.datetime.now(dt.UTC)

    def cert(cn, key, issuer_cn, issuer_key, ca):
        name = lambda n: x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, n)])  # noqa: E731
        return (x509.CertificateBuilder().subject_name(name(cn)).issuer_name(name(issuer_cn))
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=30))
                .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
                .sign(issuer_key, hashes.SHA256()))

    ca_key, key = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    return cert("CA (demo)", ca_key, "CA (demo)", ca_key, True), cert("Empresa (demo)", key, "CA (demo)", ca_key, False)


def test_production_only_trusts_accredited_issuers(monkeypatch):
    ca, leaf = _ca_and_leaf()
    impostor, _ = _ca_and_leaf()  # same name, another key
    assert trust.check(leaf, "certecf")[0] is True  # DGII's test certificates have no public CA
    assert trust.check(leaf, "ecf")[0] is False  # no bundle: fail closed
    monkeypatch.setattr(trust, "trusted_cas", lambda: (impostor,))
    assert trust.check(leaf, "ecf")[0] is False
    monkeypatch.setattr(trust, "trusted_cas", lambda: (impostor, ca))
    assert trust.check(leaf, "ecf") == (True, "trusted")


@pytest.mark.parametrize("url", ["http://example.com/x", "https://127.0.0.1/x", "https://localhost/x", "https://10.0.0.8/x",
                                 "https://169.254.169.254/latest", "file:///etc/passwd"])
def test_company_addresses_must_be_public_https(url):
    with pytest.raises(DgiiError):
        public_https_only(url)


async def test_real_gateway_talks_to_a_real_receiver(crm_app, admin, supplier):
    """HttpDgiiGateway → DGII's directory → this CRM's own receiver, over HTTP. Our DGII token must stay with DGII."""
    seen: list[httpx.Request] = []
    crm = httpx.ASGITransport(app=crm_app)

    async def forward(request: httpx.Request) -> httpx.Response:
        async with httpx.AsyncClient(transport=crm, base_url="http://crm") as c:
            r = await c.request(request.method, str(request.url).replace("https://receptor.example.com", "http://crm"),
                                content=request.read(), headers=request.headers)
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": r.headers["content-type"]})

    def handler(request: httpx.Request) -> httpx.Response:
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        seen.append(request)
        if request.url.host == "receptor.example.com":
            with ThreadPoolExecutor(1) as pool:
                return pool.submit(asyncio.run, forward(request)).result()
        if "directorio" in request.url.path:
            return httpx.Response(200, json=[{"urlRecepcion": "https://receptor.example.com/ecf/ruta-azul/fe/recepcion/api/ecf"}])
        if request.url.path.endswith("/semilla"):
            return httpx.Response(200, content=receiver.new_seed("x"))
        return httpx.Response(200, json={"token": "DGII-SECRET", "expira": "2099-01-01T00:00:00Z"})

    gw = HttpDgiiGateway("testecf", supplier, client=httpx.Client(transport=httpx.MockTransport(handler)),
                         check_url=lambda _: None)
    xml = supplier.sign(X.build_ecf(purchase(await our_rnc(admin), 7))).xml
    arecf = etree.fromstring(gw.send_ecf_to_buyer("131000001", "x.xml", xml))
    assert arecf.findtext("DetalleAcusedeRecibo/Estado") == "0"
    assert not any("DGII-SECRET" in r.headers.get("authorization", "") for r in seen
                   if r.url.host == "receptor.example.com")


