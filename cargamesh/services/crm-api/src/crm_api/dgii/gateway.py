"""Talking to DGII: one interface, two implementations.

- `HttpDgiiGateway`: the real web services (TesteCF / CerteCF / producción), per DGII's Descripción Técnica.
  It authenticates with seed → signed seed → bearer token, sends e-CF / RFCE / ANECF as multipart `xml`, and
  queries results by trackId.
- `DgiiSimulator`: an in-process stand-in that applies the checks DGII applies (signature, structure, e-NCF reuse,
  arithmetic, the RD$250,000 RFCE rule) and answers with the same JSON shapes. The CRM uses it until the courier
  is certified. `simulator_app()` also exposes it over HTTP with DGII's URL layout, so the HTTP gateway is tested
  against it.

Response shapes (DGII): reception {trackId, error, mensaje}; status {trackId, codigo, estado, rnc, eNCF,
secuenciaUtilizada, fechaRecepcion, mensajes[{valor, codigo}]}; RFCE {codigo, estado, mensajes, encf, secuenciaUtilizada}.
Codes: 0 No encontrado · 1 Aceptado · 2 Rechazado · 3 En Proceso · 4 Aceptado Condicional.
"""

from __future__ import annotations

import ipaddress
import re
import secrets
import socket
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Header, HTTPException, UploadFile
from fastapi.responses import Response
from lxml import etree

from . import schemas
from .b2b_xml import build_arecf
from .ecf_xml import RFCE_THRESHOLD_DOP, money, valid_encf, valid_rnc
from .signing import Signer, make_test_p12, verify

ESTADOS = {0: "No encontrado", 1: "Aceptado", 2: "Rechazado", 3: "En Proceso", 4: "Aceptado Condicional"}
HOSTS = {"ecf": "https://ecf.dgii.gov.do", "fc": "https://fc.dgii.gov.do"}


class DgiiError(Exception):
    """DGII could not be reached or refused the request itself (not a validation result)."""


class DgiiGateway(Protocol):
    environment: str

    def send_ecf(self, file_name: str, xml: bytes) -> dict[str, Any]: ...
    def send_rfce(self, file_name: str, xml: bytes) -> dict[str, Any]: ...
    def status(self, track_id: str) -> dict[str, Any]: ...
    def send_anecf(self, file_name: str, xml: bytes) -> dict[str, Any]: ...
    def send_acecf(self, file_name: str, xml: bytes) -> dict[str, Any]: ...
    def send_acecf_to_issuer(self, issuer_rnc: str, file_name: str, xml: bytes) -> None: ...
    def send_ecf_to_buyer(self, buyer_rnc: str, file_name: str, xml: bytes) -> bytes: ...


def public_https_only(url: str) -> None:
    """Addresses of other companies come from outside: refuse anything but HTTPS to a public host (SSRF)."""
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname:
        raise DgiiError("the company's receiver address is not HTTPS")
    try:
        addresses = {i[4][0] for i in socket.getaddrinfo(u.hostname, u.port or 443, type=socket.SOCK_STREAM)}
    except OSError:
        raise DgiiError(f"cannot resolve {u.hostname}") from None
    if not all(ipaddress.ip_address(a).is_global for a in addresses):
        raise DgiiError("the company's receiver address is not public")


# ------------------------------------------------------------------------------------------------ HTTP
class HttpDgiiGateway:
    def __init__(self, environment: str, signer: Signer, *, hosts: dict[str, str] | None = None,
                 client: httpx.Client | None = None, timeout: float = 30.0,
                 check_url: Callable[[str], None] = public_https_only):
        if environment not in ("testecf", "certecf", "ecf"):
            raise ValueError(f"unknown DGII environment {environment!r}")
        self.environment, self.signer = environment, signer
        self.hosts = hosts or HOSTS
        self.http = client or httpx.Client(timeout=timeout, headers={"Accept": "application/json"})
        self.check_url = check_url
        self._token: tuple[str, float] | None = None
        self._lock = threading.Lock()

    def _url(self, host: str, path: str) -> str:
        return f"{self.hosts[host]}/{self.environment}/{path}"

    def _call(self, method: str, url: str, **kw) -> httpx.Response:
        try:
            r = self.http.request(method, url, **kw)
        except httpx.HTTPError as exc:
            raise DgiiError(f"DGII unreachable: {type(exc).__name__}") from None
        if r.status_code in (401, 403):
            self._token = None
        if r.status_code >= 500:
            raise DgiiError(f"DGII error {r.status_code}")
        return r

    def token(self) -> str:
        with self._lock:
            if self._token and self._token[1] > time.time() + 60:
                return self._token[0]
            seed = self._call("GET", self._url("ecf", "autenticacion/api/autenticacion/semilla"))
            if seed.status_code != 200:
                raise DgiiError(f"seed request failed ({seed.status_code})")
            signed = self.signer.sign(seed.content)
            r = self._call("POST", self._url("ecf", "autenticacion/api/autenticacion/validarsemilla"),
                           files={"xml": ("semilla.xml", signed.xml, "text/xml")})
            if r.status_code != 200:
                raise DgiiError(f"authentication refused ({r.status_code}): {r.text[:200]}")
            body = r.json()
            expira = body.get("expira") or ""
            try:
                exp = datetime.fromisoformat(expira.strip().replace("Z", "+00:00")).timestamp()
            except ValueError:
                exp = time.time() + 30 * 60
            self._token = (body["token"], exp)
            return body["token"]

    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"bearer {self.token()}"}

    def _post_xml(self, host: str, path: str, file_name: str, xml: bytes) -> dict[str, Any]:
        r = self._call("POST", self._url(host, path), headers=self._auth(),
                       files={"xml": (file_name, xml, "text/xml")})
        try:
            return r.json()
        except ValueError:
            raise DgiiError(f"unexpected DGII response ({r.status_code}): {r.text[:200]}") from None

    def send_ecf(self, file_name: str, xml: bytes) -> dict[str, Any]:
        return self._post_xml("ecf", "recepcion/api/facturaselectronicas", file_name, xml)

    def send_rfce(self, file_name: str, xml: bytes) -> dict[str, Any]:
        return self._post_xml("fc", "recepcionfc/api/recepcion/ecf", file_name, xml)

    def send_anecf(self, file_name: str, xml: bytes) -> dict[str, Any]:
        return self._post_xml("ecf", "anulacionrangos/api/operaciones/anularrango", file_name, xml)

    def status(self, track_id: str) -> dict[str, Any]:
        r = self._call("GET", self._url("ecf", "consultaresultado/api/consultas/estado"),
                       params={"trackid": track_id}, headers=self._auth())
        return r.json()

    # --- commercial approvals and company-to-company delivery
    def send_acecf(self, file_name: str, xml: bytes) -> dict[str, Any]:
        return self._post_xml("ecf", "aprobacioncomercial/api/aprobacioncomercial", file_name, xml)

    def directory(self, rnc: str) -> dict[str, Any]:
        """Where a company receives e-CF: {urlRecepcion, urlAceptacion, urlOpcional}, from DGII's directory."""
        r = self._call("GET", self._url("ecf", "consultadirectorio/api/consultas/obtenerdirectorioporrnc"),
                       params={"RNC": rnc}, headers=self._auth())
        try:
            body = r.json()
        except ValueError:
            body = None
        entry = body[0] if isinstance(body, list) and body else body
        if r.status_code != 200 or not isinstance(entry, dict) or not entry.get("urlRecepcion"):
            raise DgiiError(f"RNC {rnc} is not in DGII's directory of electronic receivers")
        return entry

    def _company_call(self, method: str, base: str, path: str, **kw) -> httpx.Response:
        # Some companies register the full service URL instead of the base: keep what comes before /fe/.
        url = re.split(r"/fe(?:/|$)", base.strip(), flags=re.IGNORECASE)[0].rstrip("/") + path
        self.check_url(url)
        try:  # never through _call / _auth: our DGII token must not reach another company
            r = self.http.request(method, url, follow_redirects=False, **kw)
        except httpx.HTTPError as exc:
            raise DgiiError(f"receiver unreachable: {type(exc).__name__}") from None
        if r.status_code != 200:
            raise DgiiError(f"receiver answered {r.status_code}")
        return r

    def _deliver(self, rnc: str, service: str, path: str, file_name: str, xml: bytes) -> bytes:
        entry = self.directory(rnc)
        auth = entry.get("urlOpcional") or entry["urlRecepcion"]
        seed = self._company_call("GET", auth, "/fe/autenticacion/api/semilla")
        signed = self.signer.sign(seed.content)
        r = self._company_call("POST", auth, "/fe/autenticacion/api/validacioncertificado",
                               files={"xml": ("semilla.xml", signed.xml, "text/xml")})
        try:
            token = r.json()["token"]
        except (ValueError, KeyError, TypeError):
            raise DgiiError("receiver did not return a token") from None
        return self._company_call("POST", entry.get(service) or entry["urlRecepcion"], path,
                                  headers={"Authorization": f"bearer {token}"},
                                  files={"xml": (file_name, xml, "text/xml")}).content

    def send_acecf_to_issuer(self, issuer_rnc: str, file_name: str, xml: bytes) -> None:
        self._deliver(issuer_rnc, "urlAceptacion", "/fe/aprobacioncomercial/api/ecf", file_name, xml)

    def send_ecf_to_buyer(self, buyer_rnc: str, file_name: str, xml: bytes) -> bytes:
        return self._deliver(buyer_rnc, "urlRecepcion", "/fe/recepcion/api/ecf", file_name, xml)


# ------------------------------------------------------------------------------------------- simulator
def _messages(*pairs: tuple[str, int]) -> list[dict[str, Any]]:
    return [{"valor": v, "codigo": c} for v, c in pairs]


class DgiiSimulator:
    """Thread-safe in-memory DGII. Keeps every received e-NCF, so reuse and status queries behave like the real thing."""

    environment = "simulator"

    def __init__(self, processing_seconds: float = 0.0):
        self.processing_seconds = processing_seconds  # >0 makes the first status query answer "En Proceso"
        self._lock = threading.Lock()
        self._seeds: dict[str, float] = {}
        self._tokens: dict[str, float] = {}
        self._by_track: dict[str, dict[str, Any]] = {}
        self._used: set[tuple[str, str]] = set()  # (rnc, encf) with sequence consumed

    # --- authentication (used by the HTTP facade)
    def seed_xml(self) -> bytes:
        value = str(uuid.uuid4())
        with self._lock:
            self._seeds[value] = time.time() + 120
        now = datetime.now(UTC).isoformat()
        return (f'<?xml version="1.0" encoding="utf-8"?><SemillaModel><valor>{value}</valor>'
                f"<fecha>{now}</fecha></SemillaModel>").encode()

    def validate_seed(self, signed: bytes) -> dict[str, Any]:
        ok, why, _ = verify(signed)
        value = etree.fromstring(signed).findtext("valor") or ""
        with self._lock:
            exp = self._seeds.pop(value, 0)
            if not ok or exp < time.time():
                raise PermissionError(why if not ok else "seed expired or unknown")
            token = secrets.token_urlsafe(24)
            self._tokens[token] = time.time() + 3600
        t = datetime.now(UTC)
        return {"token": token, "expira": (t + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
                "expedido": t.isoformat().replace("+00:00", "Z")}

    def check_token(self, authorization: str | None) -> None:
        token = (authorization or "")[7:].strip()
        if self._tokens.get(token, 0) < time.time():
            raise PermissionError("token inválido o expirado")

    # --- e-CF reception
    def send_ecf(self, file_name: str, xml: bytes) -> dict[str, Any]:
        track = str(uuid.uuid4())
        result = self._evaluate(xml, rfce=False)
        result.update(trackId=track, fechaRecepcion=datetime.now(UTC).isoformat(), received=time.time())
        with self._lock:
            self._by_track[track] = result
            if result["secuenciaUtilizada"] and result["eNCF"]:
                self._used.add((result["rnc"], result["eNCF"]))
        return {"trackId": track, "error": None, "mensaje": None}

    def status(self, track_id: str) -> dict[str, Any]:
        with self._lock:
            r = self._by_track.get(track_id)
        if r is None:
            return {"trackId": track_id, "codigo": 0, "estado": ESTADOS[0], "rnc": None, "eNCF": None,
                    "secuenciaUtilizada": False, "fechaRecepcion": None, "mensajes": []}
        if time.time() - r["received"] < self.processing_seconds:
            return {**{k: v for k, v in r.items() if k != "received"}, "codigo": 3, "estado": ESTADOS[3],
                    "mensajes": []}
        return {k: v for k, v in r.items() if k != "received"}

    def send_rfce(self, file_name: str, xml: bytes) -> dict[str, Any]:
        r = self._evaluate(xml, rfce=True)
        with self._lock:
            if r["secuenciaUtilizada"] and r["eNCF"]:
                self._used.add((r["rnc"], r["eNCF"]))
        return {"codigo": r["codigo"], "estado": r["estado"], "mensajes": r["mensajes"], "encf": r["eNCF"],
                "secuenciaUtilizada": r["secuenciaUtilizada"]}

    def send_anecf(self, file_name: str, xml: bytes) -> dict[str, Any]:
        ok, why, _ = verify(xml)
        if not ok:
            return {"codigo": 2, "estado": ESTADOS[2], "mensajes": _messages((why, 1))}
        root = etree.fromstring(xml)
        rnc = root.findtext("Encabezado/RncEmisor") or ""
        burned = []
        for sec in root.iter("Secuencias"):
            a, b = sec.findtext("SecuenciaeNCFDesde") or "", sec.findtext("SecuenciaeNCFHasta") or ""
            for n in range(int(a[3:]), int(b[3:]) + 1):
                encf = f"{a[:3]}{n:010d}"
                with self._lock:
                    if (rnc, encf) in self._used:
                        burned.append(encf)
                    self._used.add((rnc, encf))
        if burned:
            return {"codigo": 2, "estado": ESTADOS[2],
                    "mensajes": _messages((f"e-NCF ya utilizados: {', '.join(burned[:5])}", 2))}
        return {"codigo": 1, "estado": ESTADOS[1], "mensajes": []}

    # --- commercial approvals; the "other company" is simulated too, and always answers
    def send_acecf(self, file_name: str, xml: bytes) -> dict[str, Any]:
        ok, why, _ = verify(xml)
        problems = schemas.errors(etree.fromstring(xml)) if ok else [why]
        if problems:
            return {"codigo": 2, "estado": "Aprobación Comercial rechazada", "mensaje": problems}
        return {"codigo": 1, "estado": "Aprobación Comercial aceptada", "mensaje": []}

    def send_acecf_to_issuer(self, issuer_rnc: str, file_name: str, xml: bytes) -> None:
        if self.send_acecf(file_name, xml)["codigo"] != 1:
            raise DgiiError("receiver answered 400")

    def send_ecf_to_buyer(self, buyer_rnc: str, file_name: str, xml: bytes) -> bytes:
        root = etree.fromstring(xml)
        arecf = build_arecf(root.findtext("Encabezado/Emisor/RNCEmisor") or "", buyer_rnc,
                            root.findtext("Encabezado/IdDoc/eNCF") or "", datetime.now(UTC) - timedelta(hours=4))
        return Signer.from_p12(make_test_p12("simulator", buyer_rnc), "simulator").sign(arecf).xml

    # --- validation shared by reception and RFCE
    def _evaluate(self, xml: bytes, *, rfce: bool) -> dict[str, Any]:
        out: dict[str, Any] = {"codigo": 1, "estado": ESTADOS[1], "rnc": None, "eNCF": None,
                               "secuenciaUtilizada": True, "mensajes": []}

        def reject(msg: str, code: int, *, reusable: bool) -> dict[str, Any]:
            out.update(codigo=2, estado=ESTADOS[2], secuenciaUtilizada=not reusable,
                       mensajes=_messages((msg, code)))
            return out

        ok, why, _ = verify(xml)
        if not ok:
            return reject(f"Certificado y/o firma inválida: {why}", 1, reusable=True)
        root = etree.fromstring(xml)
        expected_root = "RFCE" if rfce else "ECF"
        if root.tag != expected_root:
            return reject(f"Estructura no válida: se esperaba {expected_root}", 2, reusable=True)
        rnc = root.findtext("Encabezado/Emisor/RNCEmisor") or ""
        encf = root.findtext("Encabezado/IdDoc/eNCF") or ""
        typ = int(root.findtext("Encabezado/IdDoc/TipoeCF") or 0)
        out.update(rnc=rnc, eNCF=encf)
        problems = schemas.errors(root)
        if problems:
            return reject(f"Estructura no válida: {problems[0]}", 2, reusable=True)
        if not valid_rnc(rnc) or not valid_encf(encf, typ):
            return reject("Estructura no válida: RNCEmisor o eNCF", 2, reusable=True)
        with self._lock:
            if (rnc, encf) in self._used:
                return reject("e-NCF ya fue utilizado", 3, reusable=False)
        tot = root.find("Encabezado/Totales")
        get = lambda tag: Decimal(tot.findtext(tag) or "0")  # noqa: E731
        total = get("MontoTotal")
        if typ == 32 and not rfce and total < RFCE_THRESHOLD_DOP:
            return reject("Factura de consumo menor a RD$250,000: remitir resumen (RFCE)", 4, reusable=True)
        if typ == 31 and not valid_rnc(root.findtext("Encabezado/Comprador/RNCComprador") or ""):
            return reject("RNCComprador requerido para crédito fiscal", 5, reusable=False)
        expected_total = money(get("MontoGravadoTotal") + get("MontoExento") + get("TotalITBIS")
                               + get("MontoImpuestoAdicional"))
        if expected_total != money(total):
            return reject(f"MontoTotal {total} no cuadra con sus componentes ({expected_total})", 6, reusable=False)
        itbis_expected = money(get("MontoGravadoI1") * Decimal("0.18"))
        delta = abs(itbis_expected - get("TotalITBIS1"))
        if delta > Decimal("1.00"):
            return reject(f"TotalITBIS1 no corresponde al 18% de MontoGravadoI1 ({itbis_expected})", 7,
                          reusable=False)
        if delta > 0:
            out.update(codigo=4, estado=ESTADOS[4], mensajes=_messages(("Diferencia de redondeo en ITBIS", 8)))
        if not rfce:
            lines = sum(Decimal(i.findtext("MontoItem") or "0") for i in root.iter("Item"))
            billed = get("MontoGravadoTotal") + get("MontoExento") + get("MontoNoFacturable")
            if money(lines) != money(billed):
                return reject(f"La suma de MontoItem ({lines}) no cuadra con los totales ({billed})", 9,
                              reusable=False)
        return out


def simulator_app(sim: DgiiSimulator):
    """DGII's URL layout over a simulator, for exercising HttpDgiiGateway end to end (tests, demos)."""
    app = FastAPI(title="DGII e-CF simulator (CargaMesh)")

    def guard(authorization: str | None) -> None:
        try:
            sim.check_token(authorization)
        except PermissionError as exc:
            raise HTTPException(401, str(exc)) from None

    @app.get("/{host}/{env}/autenticacion/api/autenticacion/semilla")
    def semilla(host: str, env: str) -> Response:
        return Response(sim.seed_xml(), media_type="application/xml")

    @app.post("/{host}/{env}/autenticacion/api/autenticacion/validarsemilla")
    async def validar(host: str, env: str, xml: UploadFile) -> dict:
        try:
            return sim.validate_seed(await xml.read())
        except PermissionError as exc:
            raise HTTPException(401, str(exc)) from None

    @app.post("/{host}/{env}/recepcion/api/facturaselectronicas")
    async def recepcion(host: str, env: str, xml: UploadFile, authorization: str | None = Header(None)) -> dict:
        guard(authorization)
        return sim.send_ecf(xml.filename or "", await xml.read())

    @app.post("/{host}/{env}/recepcionfc/api/recepcion/ecf")
    async def recepcion_fc(host: str, env: str, xml: UploadFile, authorization: str | None = Header(None)) -> dict:
        guard(authorization)
        return sim.send_rfce(xml.filename or "", await xml.read())

    @app.post("/{host}/{env}/anulacionrangos/api/operaciones/anularrango")
    async def anular(host: str, env: str, xml: UploadFile, authorization: str | None = Header(None)) -> dict:
        guard(authorization)
        return sim.send_anecf(xml.filename or "", await xml.read())

    @app.get("/{host}/{env}/consultaresultado/api/consultas/estado")
    def estado(host: str, env: str, trackid: str, authorization: str | None = Header(None)) -> dict:
        guard(authorization)
        return sim.status(trackid)

    return app
