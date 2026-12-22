"""DGII e-CF core: XML element order, signatures (checked by an independent verifier), simulator rules, HTTP flow."""

from __future__ import annotations

import socket
import threading
import time
from datetime import date, datetime
from decimal import Decimal

import httpx
import pytest
import uvicorn
from crm_api.dgii import ecf_xml as X
from crm_api.dgii import schemas
from crm_api.dgii.gateway import DgiiSimulator, HttpDgiiGateway, simulator_app
from crm_api.dgii.signing import Signer, make_test_p12, verify
from lxml import etree
from signxml import XMLVerifier

ISSUER = X.Issuer(rnc="131000001", legal_name="Ruta Azul Courier SRL (demo)", address="Av. 27 de Febrero 100",
                  trade_name="Ruta Azul (demo)", phone="809-555-0100", email="facturas@example.com")


@pytest.fixture(scope="module")
def signer() -> Signer:
    return Signer.from_p12(make_test_p12("pw", ISSUER.rnc), "pw")


def e31(seq: int = 1, **kw) -> X.Ecf:
    base = dict(ecf_type=31, encf=X.make_encf(31, seq), issue_date=date(2026, 12, 18), issuer=ISSUER,
                buyer=X.Buyer(doc="101010101", name="Importadora Caribe SRL (demo)"),
                seq_expires_on=date(2027, 12, 31), fx_usd=Decimal("60.50"),
                lines=[X.Line("Flete aéreo Miami–RD", Decimal("907.50")),
                       X.Line("Impuestos aduanales (DGA)", Decimal("2613.60"), indicator=4, is_service=False)],
                signed_at=datetime(2026, 12, 18, 10, 30, 0))
    return X.Ecf(**{**base, **kw})


def tags(el) -> list[str]:
    return [c.tag for c in el]


def test_e31_element_order_and_totals():
    root = X.build_ecf(e31())
    assert tags(root) == ["Encabezado", "DetallesItems", "FechaHoraFirma"]
    enc = root.find("Encabezado")
    assert tags(enc) == ["Version", "IdDoc", "Emisor", "Comprador", "Totales", "OtraMoneda"]
    assert tags(enc.find("IdDoc")) == ["TipoeCF", "eNCF", "FechaVencimientoSecuencia", "IndicadorMontoGravado",
                                       "TipoIngresos", "TipoPago"]
    assert tags(enc.find("Totales")) == ["MontoGravadoTotal", "MontoGravadoI1", "MontoExento", "ITBIS1", "TotalITBIS",
                                         "TotalITBIS1", "MontoTotal"]
    t = {c.tag: c.text for c in enc.find("Totales")}
    # 907.50 taxed → ITBIS 163.35; + exempt 2613.60 → 3684.45
    assert t == {"MontoGravadoTotal": "907.50", "MontoGravadoI1": "907.50", "MontoExento": "2613.60", "ITBIS1": "18",
                 "TotalITBIS": "163.35", "TotalITBIS1": "163.35", "MontoTotal": "3684.45"}
    assert enc.findtext("Emisor/FechaEmision") == "18-12-2026"
    assert root.findtext("FechaHoraFirma") == "18-12-2026 10:30:00"
    item = root.find("DetallesItems/Item")
    assert tags(item) == ["NumeroLinea", "IndicadorFacturacion", "NombreItem", "IndicadorBienoServicio",
                          "CantidadItem", "PrecioUnitarioItem", "MontoItem"]
    assert enc.findtext("OtraMoneda/MontoTotalOtraMoneda") == "60.90"  # 3684.45 / 60.50


def test_e32_and_e34_shapes():
    e32 = X.build_ecf(e31(ecf_type=32, encf=X.make_encf(32, 5), seq_expires_on=None, buyer=X.Buyer()))
    assert "FechaVencimientoSecuencia" not in tags(e32.find("Encabezado/IdDoc"))
    assert e32.find("Encabezado/Comprador") is not None and len(e32.find("Encabezado/Comprador")) == 0
    e34 = X.build_ecf(e31(ecf_type=34, encf=X.make_encf(34, 1), seq_expires_on=None, ref_encf="E310000000001",
                          ref_date=date(2026, 10, 1), ref_code=3, ref_reason="Ajuste de peso"))
    assert tags(e34.find("Encabezado/IdDoc"))[:3] == ["TipoeCF", "eNCF", "IndicadorNotaCredito"]
    assert e34.findtext("Encabezado/IdDoc/IndicadorNotaCredito") == "1"  # > 30 days after the original
    assert tags(e34)[-2:] == ["InformacionReferencia", "FechaHoraFirma"]
    assert tags(e34.find("InformacionReferencia")) == ["NCFModificado", "FechaNCFModificado", "CodigoModificacion",
                                                       "RazonModificacion"]


@pytest.mark.parametrize("bad, message", [
    (dict(buyer=X.Buyer(doc="", name="x")), "requires the buyer's RNC"),
    (dict(seq_expires_on=None), "sequence expiry"),
    (dict(encf="E320000000001"), "is not E31"),
    (dict(issuer=X.Issuer(rnc="12", legal_name="x", address="y")), "issuer RNC"),
    (dict(lines=[]), "at least one line"),
    (dict(payment_type=2), "due date"),
])
def test_validation_refuses_what_dgii_would_reject(bad, message):
    with pytest.raises(X.EcfValidationError, match=message):
        X.build_ecf(e31(**bad))


def test_signature_matches_dgii_profile_and_verifies_independently(signer):
    signed = signer.sign(X.build_ecf(e31()))
    root = etree.fromstring(signed.xml)
    ds = "{http://www.w3.org/2000/09/xmldsig#}"
    sig = root[-1]
    assert sig.tag == f"{ds}Signature" and root[-2].tag == "FechaHoraFirma"
    algos = [e.get("Algorithm") for e in sig.iter() if e.get("Algorithm")]
    assert algos == ["http://www.w3.org/TR/2001/REC-xml-c14n-20010315",
                     "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256",
                     "http://www.w3.org/2000/09/xmldsig#enveloped-signature",
                     "http://www.w3.org/2001/04/xmlenc#sha256"]
    assert sig.find(f"{ds}SignedInfo/{ds}Reference").get("URI") == ""
    assert signed.security_code == sig.findtext(f"{ds}SignatureValue")[:6] and len(signed.security_code) == 6
    XMLVerifier().verify(signed.xml, x509_cert=signer.cert)  # independent implementation agrees
    assert verify(signed.xml)[0]
    tampered = signed.xml.replace(b"<MontoTotal>3684.45<", b"<MontoTotal>1.00<")
    assert verify(tampered)[:2] == (False, "digest mismatch: document altered after signing")


def test_timbre_urls_follow_dgii_examples(signer):
    doc = e31()
    url = X.timbre_url("testecf", doc, doc.totals().total, datetime(2026, 12, 18, 9, 0, 0), "dcp79q")
    assert url == ("https://ecf.dgii.gov.do/testecf/consultatimbre?rncemisor=131000001&rnccomprador=101010101"
                   "&encf=E310000000001&fechaemision=18-12-2026&montototal=3684.45"
                   "&fechafirma=18-12-2026%2009:00:00&codigoseguridad=dcp79q")
    small = e31(ecf_type=32, encf="E320000000064", seq_expires_on=None, buyer=X.Buyer())
    assert X.timbre_url("testecf", small, Decimal("6225.09"), datetime.now(), "uabnyh") == (
        "https://fc.dgii.gov.do/testecf/consultatimbrefc?rncemisor=131000001&encf=E320000000064"
        "&montototal=6225.09&codigoseguridad=uabnyh")


def test_simulator_rules(signer):
    sim = DgiiSimulator()
    ok = signer.sign(X.build_ecf(e31(seq=10)))
    track = sim.send_ecf(X.file_name(ISSUER.rnc, "E310000000010"), ok.xml)["trackId"]
    assert sim.status(track)["estado"] == "Aceptado"
    dup = sim.status(sim.send_ecf("x.xml", ok.xml)["trackId"])
    assert dup["codigo"] == 2 and dup["secuenciaUtilizada"] is True  # e-NCF reuse burns nothing new but is refused
    small = e31(seq=1, ecf_type=32, encf="E320000000001", seq_expires_on=None, buyer=X.Buyer())
    signed_small = signer.sign(X.build_ecf(small))
    wrong_route = sim.status(sim.send_ecf("x.xml", signed_small.xml)["trackId"])
    assert wrong_route["codigo"] == 2 and wrong_route["secuenciaUtilizada"] is False  # may be reused via RFCE
    rfce = signer.sign(X.build_rfce(small, signed_small.security_code))
    assert sim.send_rfce("x.xml", rfce.xml)["estado"] == "Aceptado"
    unbalanced = etree.tostring(X.build_ecf(e31(seq=11))).replace(b"<MontoTotal>3684.45<", b"<MontoTotal>3684.46<")
    bad = signer.sign(etree.fromstring(unbalanced))  # validly signed, but the totals don't add up
    assert sim.status(sim.send_ecf("x.xml", bad.xml)["trackId"])["codigo"] == 2


def test_anecf_build_and_simulated_annulment(signer):
    root = X.build_anecf(ISSUER.rnc, [(32, "E320000000020", "E320000000024")], datetime(2026, 12, 18, 11, 0))
    assert root.findtext("Encabezado/CantidadeNCFAnulados") == "5"
    assert DgiiSimulator().send_anecf("a.xml", signer.sign(root).xml)["estado"] == "Aceptado"


def _serve(app) -> tuple[str, uvicorn.Server]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{sock.getsockname()[1]}", server


def test_http_gateway_full_flow_against_simulator(signer):
    sim = DgiiSimulator()
    base, server = _serve(simulator_app(sim))
    try:
        gw = HttpDgiiGateway("testecf", signer, hosts={"ecf": f"{base}/ecf", "fc": f"{base}/fc"},
                             client=httpx.Client(timeout=10))
        doc = e31(seq=20)
        track = gw.send_ecf(X.file_name(ISSUER.rnc, doc.encf), signer.sign(X.build_ecf(doc)).xml)["trackId"]
        assert gw.status(track)["estado"] == "Aceptado"
        small = e31(seq=21, ecf_type=32, encf="E320000000021", seq_expires_on=None, buyer=X.Buyer())
        s = signer.sign(X.build_ecf(small))
        assert gw.send_rfce("r.xml", signer.sign(X.build_rfce(small, s.security_code)).xml)["codigo"] == 1
        token = gw.token()
        assert gw.token() == token  # cached until shortly before expiry
        r = httpx.post(f"{base}/ecf/testecf/recepcion/api/facturaselectronicas",
                       files={"xml": ("x.xml", b"<ECF/>", "text/xml")}, headers={"Authorization": "bearer nope"})
        assert r.status_code == 401
    finally:
        server.should_exit = True


@pytest.mark.parametrize("ecf_type", [31, 32, 34])
def test_ecf_matches_the_dgii_schema(signer, ecf_type):
    kw: dict = {"ecf_type": ecf_type, "encf": X.make_encf(ecf_type, 1)}
    if ecf_type != 31:
        kw["seq_expires_on"] = None
    if ecf_type == 34:
        kw.update(ref_encf="E310000000001", ref_date=date(2026, 12, 1), ref_code=3)
    assert schemas.errors(etree.fromstring(signer.sign(X.build_ecf(e31(**kw))).xml)) == []


@pytest.mark.parametrize("buyer", [X.Buyer(), X.Buyer(foreign_id="P1234567", name="Ana"), X.Buyer(doc="00100000011")])
def test_rfce_and_anecf_match_the_dgii_schema(signer, buyer):
    """An anonymous buyer still needs an (empty) Comprador element."""
    doc = e31(ecf_type=32, encf=X.make_encf(32, 1), seq_expires_on=None, buyer=buyer)
    code = signer.sign(X.build_ecf(doc)).security_code
    assert schemas.errors(etree.fromstring(signer.sign(X.build_rfce(doc, code)).xml)) == []
    anecf = X.build_anecf(ISSUER.rnc, [(31, "E310000000005", "E310000000006")], datetime(2026, 12, 18, 10, 30))
    assert schemas.errors(etree.fromstring(signer.sign(anecf).xml)) == []


def test_every_vendored_schema_compiles():
    assert all(schemas.schema(kind) is not None for kind in schemas.FILES)


def test_vault_accepts_fernet_and_terraform_style_keys():
    from crm_api.vault import fernet_for
    from cryptography.fernet import Fernet

    native = Fernet.generate_key()
    assert fernet_for(native).decrypt(Fernet(native).encrypt(b"p12")) == b"p12"
    tf_style = "a" * 48  # random_password(length=48, special=false)
    token = fernet_for(tf_style).encrypt(b"p12")
    assert fernet_for(tf_style).decrypt(token) == b"p12"
