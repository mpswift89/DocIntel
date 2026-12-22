"""Build e-CF (types 31, 32, 34), RFCE and ANECF XML in the exact element order of DGII's XSDs v1.0.

Pure functions over dataclasses: no database, no network. Element order and code values:
docs/dgii/ECF_SPEC_NOTES.md §3 and §5. The CRM always sends IndicadorMontoGravado=0, so item amounts exclude ITBIS.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import quote

from lxml import etree

TWO = Decimal("0.01")
ITBIS1_RATE = Decimal("18")
RFCE_THRESHOLD_DOP = Decimal("250000.00")  # E32 below this go to the RFCE service, not to reception

ECF_TYPES = {31: "Factura de Crédito Fiscal Electrónica", 32: "Factura de Consumo Electrónica",
             33: "Nota de Débito Electrónica", 34: "Nota de Crédito Electrónica"}

ENVIRONMENTS = ("testecf", "certecf", "ecf")


class EcfValidationError(ValueError):
    pass


def money(v: Decimal | float | int | str) -> Decimal:
    return Decimal(str(v)).quantize(TWO, rounding=ROUND_HALF_UP)


def fmt(v: Decimal) -> str:
    return f"{money(v):.2f}"


def fdate(d: date) -> str:
    return d.strftime("%d-%m-%Y")


def fdatetime(t: datetime) -> str:
    return t.strftime("%d-%m-%Y %H:%M:%S")


def valid_rnc(value: str) -> bool:
    """RNC is 9 digits; cédula is 11 (XSD RNCValidationType)."""
    return bool(re.fullmatch(r"\d{9}|\d{11}", value or ""))


def valid_encf(value: str, ecf_type: int | None = None) -> bool:
    if not re.fullmatch(r"E\d{12}", value or ""):
        return False
    return ecf_type is None or value[1:3] == f"{ecf_type:02d}"


def make_encf(ecf_type: int, seq: int) -> str:
    if not 0 < seq < 10**10:
        raise EcfValidationError("e-NCF sequence out of range")
    return f"E{ecf_type:02d}{seq:010d}"


@dataclass
class Issuer:
    rnc: str
    legal_name: str
    address: str
    trade_name: str = ""
    municipio: str = ""
    provincia: str = ""
    phone: str = ""
    email: str = ""
    website: str = ""
    activity: str = ""


@dataclass
class Buyer:
    doc: str = ""  # RNC (9) or cédula (11); empty for anonymous consumer invoices
    name: str = ""
    foreign_id: str = ""  # passport / foreign ID → IdentificadorExtranjero (E32 only)
    email: str = ""
    address: str = ""


@dataclass
class Line:
    name: str  # NombreItem, max 80
    unit_price: Decimal  # DOP, without ITBIS
    quantity: Decimal = Decimal("1")
    indicator: int = 1  # IndicadorFacturacion: 0 no facturable · 1 ITBIS 18% · 3 ITBIS 0% · 4 exento
    is_service: bool = True
    description: str = ""

    @property
    def amount(self) -> Decimal:
        return money(self.unit_price * self.quantity)


@dataclass
class Totals:
    taxed: Decimal
    exempt: Decimal
    non_billable: Decimal
    itbis: Decimal

    @property
    def total(self) -> Decimal:  # MontoTotal = gravado + exento + ITBIS (non-billable stays outside)
        return money(self.taxed + self.exempt + self.itbis)


@dataclass
class Ecf:
    ecf_type: int
    encf: str
    issue_date: date
    issuer: Issuer
    buyer: Buyer
    lines: list[Line]
    seq_expires_on: date | None = None  # required for E31
    income_type: str = "01"
    payment_type: int = 1  # 1 contado · 2 crédito · 3 gratuito
    payment_due: date | None = None
    payment_forms: list[tuple[int, Decimal]] = field(default_factory=list)  # (FormaPago, MontoPago)
    internal_number: str = ""
    fx_usd: Decimal | None = None  # TipoCambio when an OtraMoneda (USD) section is wanted
    # E34
    ref_encf: str = ""
    ref_date: date | None = None
    ref_code: int | None = None
    ref_reason: str = ""
    signed_at: datetime | None = None

    def totals(self) -> Totals:
        taxed = sum((ln.amount for ln in self.lines if ln.indicator == 1), Decimal(0))
        exempt = sum((ln.amount for ln in self.lines if ln.indicator in (3, 4)), Decimal(0))
        non_billable = sum((ln.amount for ln in self.lines if ln.indicator == 0), Decimal(0))
        itbis = money(taxed * ITBIS1_RATE / 100)
        return Totals(money(taxed), money(exempt), money(non_billable), itbis)

    @property
    def goes_to_rfce(self) -> bool:
        return self.ecf_type == 32 and self.totals().total < RFCE_THRESHOLD_DOP


def validate(doc: Ecf) -> list[str]:
    """Business validations DGII applies, so the CRM can refuse to sign a document DGII would reject."""
    errs: list[str] = []
    if doc.ecf_type not in (31, 32, 34):
        errs.append(f"unsupported e-CF type {doc.ecf_type}")
    if not valid_encf(doc.encf, doc.ecf_type):
        errs.append(f"e-NCF {doc.encf!r} is not E{doc.ecf_type:02d} + 10 digits")
    if not valid_rnc(doc.issuer.rnc):
        errs.append("issuer RNC must be 9 or 11 digits")
    if not doc.issuer.legal_name or not doc.issuer.address:
        errs.append("issuer legal name and address are required")
    if not doc.lines:
        errs.append("at least one line is required")
    if len(doc.lines) > 1000:
        errs.append("at most 1000 lines per e-CF")
    for i, ln in enumerate(doc.lines, 1):
        if ln.amount <= 0:
            errs.append(f"line {i}: amount must be positive")
        if ln.indicator not in (0, 1, 3, 4):
            errs.append(f"line {i}: unsupported IndicadorFacturacion {ln.indicator}")
    if doc.ecf_type == 31:
        if not valid_rnc(doc.buyer.doc):
            errs.append("E31 (crédito fiscal) requires the buyer's RNC or cédula")
        if not doc.buyer.name:
            errs.append("E31 requires the buyer's legal name")
        if doc.seq_expires_on is None:
            errs.append("E31 requires the sequence expiry date (FechaVencimientoSecuencia)")
    if doc.ecf_type == 32 and doc.totals().total >= RFCE_THRESHOLD_DOP and not (doc.buyer.doc or doc.buyer.foreign_id):
        errs.append("consumer invoices of RD$250,000 or more must identify the buyer")
    if doc.buyer.doc and not valid_rnc(doc.buyer.doc):
        errs.append("buyer document must be an RNC (9 digits) or cédula (11 digits)")
    if doc.ecf_type == 34:
        if not doc.ref_encf or doc.ref_date is None or doc.ref_code not in (1, 2, 3, 4, 5):
            errs.append("E34 requires the modified e-NCF, its date and CodigoModificacion 1–5")
    if doc.payment_type == 2 and doc.payment_due is None:
        errs.append("credit sales need a due date (FechaLimitePago)")
    if doc.payment_forms and money(sum((a for _, a in doc.payment_forms), Decimal(0))) != doc.totals().total:
        errs.append("payment forms must add up to the invoice total")
    return errs


# ------------------------------------------------------------------------------------------------ builders
def _el(parent: etree._Element, tag: str, value: object | None = None) -> etree._Element:
    child = etree.SubElement(parent, tag)
    if value is not None:
        child.text = value if isinstance(value, str) else str(value)
    return child


def _opt(parent: etree._Element, tag: str, value: str | None) -> None:
    if value:
        _el(parent, tag, value)


def build_ecf(doc: Ecf) -> etree._Element:
    errs = validate(doc)
    if errs:
        raise EcfValidationError("; ".join(errs))
    t, typ = doc.totals(), doc.ecf_type
    root = etree.Element("ECF")
    enc = _el(root, "Encabezado")
    _el(enc, "Version", "1.0")

    iddoc = _el(enc, "IdDoc")
    _el(iddoc, "TipoeCF", typ)
    _el(iddoc, "eNCF", doc.encf)
    if typ == 31:
        _el(iddoc, "FechaVencimientoSecuencia", fdate(doc.seq_expires_on))
    if typ == 34:
        days = (doc.issue_date - doc.ref_date).days if doc.ref_date else 0
        _el(iddoc, "IndicadorNotaCredito", 1 if days > 30 else 0)
    _el(iddoc, "IndicadorMontoGravado", 0)
    _el(iddoc, "TipoIngresos", doc.income_type)
    _el(iddoc, "TipoPago", doc.payment_type)
    if doc.payment_due:
        _el(iddoc, "FechaLimitePago", fdate(doc.payment_due))
    if doc.payment_forms and typ != 34:
        tabla = _el(iddoc, "TablaFormasPago")
        for forma, monto in doc.payment_forms[:7]:
            fp = _el(tabla, "FormaDePago")
            _el(fp, "FormaPago", forma)
            _el(fp, "MontoPago", fmt(monto))

    em, i = _el(enc, "Emisor"), doc.issuer
    _el(em, "RNCEmisor", i.rnc)
    _el(em, "RazonSocialEmisor", i.legal_name[:150])
    _opt(em, "NombreComercial", i.trade_name[:150])
    _el(em, "DireccionEmisor", i.address[:100])
    _opt(em, "Municipio", i.municipio)
    _opt(em, "Provincia", i.provincia)
    if i.phone:
        _el(_el(em, "TablaTelefonoEmisor"), "TelefonoEmisor", i.phone)
    _opt(em, "CorreoEmisor", i.email[:80])
    _opt(em, "WebSite", i.website[:50])
    _opt(em, "ActividadEconomica", i.activity[:100])
    _opt(em, "NumeroFacturaInterna", doc.internal_number[:20])
    _el(em, "FechaEmision", fdate(doc.issue_date))

    b = doc.buyer
    if typ != 34 or b.doc or b.name:  # E34 makes Comprador optional
        co = _el(enc, "Comprador")
        _opt(co, "RNCComprador", b.doc)
        if typ == 32 and not b.doc:
            _opt(co, "IdentificadorExtranjero", b.foreign_id[:20])
        _opt(co, "RazonSocialComprador", b.name[:150])
        _opt(co, "CorreoComprador", b.email[:80])
        _opt(co, "DireccionComprador", b.address[:100])

    tot = _el(enc, "Totales")
    if t.taxed:
        _el(tot, "MontoGravadoTotal", fmt(t.taxed))
        _el(tot, "MontoGravadoI1", fmt(t.taxed))
    if t.exempt:
        _el(tot, "MontoExento", fmt(t.exempt))
    if t.taxed:
        _el(tot, "ITBIS1", int(ITBIS1_RATE))
        _el(tot, "TotalITBIS", fmt(t.itbis))
        _el(tot, "TotalITBIS1", fmt(t.itbis))
    _el(tot, "MontoTotal", fmt(t.total))
    if t.non_billable:
        _el(tot, "MontoNoFacturable", fmt(t.non_billable))
        _el(tot, "ValorPagar", fmt(t.total + t.non_billable))

    if doc.fx_usd:
        fx = money(doc.fx_usd)
        om = _el(enc, "OtraMoneda")
        _el(om, "TipoMoneda", "USD")
        _el(om, "TipoCambio", f"{fx:.2f}")
        conv = lambda v: fmt(v / fx)  # noqa: E731
        if t.taxed:
            _el(om, "MontoGravadoTotalOtraMoneda", conv(t.taxed))
            _el(om, "MontoGravado1OtraMoneda", conv(t.taxed))
        if t.exempt:
            _el(om, "MontoExentoOtraMoneda", conv(t.exempt))
        if t.taxed:
            _el(om, "TotalITBISOtraMoneda", conv(t.itbis))
            _el(om, "TotalITBIS1OtraMoneda", conv(t.itbis))
        _el(om, "MontoTotalOtraMoneda", conv(t.total))

    det = _el(root, "DetallesItems")
    for n, ln in enumerate(doc.lines, 1):
        it = _el(det, "Item")
        _el(it, "NumeroLinea", n)
        _el(it, "IndicadorFacturacion", ln.indicator)
        _el(it, "NombreItem", ln.name[:80])
        _el(it, "IndicadorBienoServicio", 2 if ln.is_service else 1)
        _opt(it, "DescripcionItem", ln.description[:1000])
        _el(it, "CantidadItem", fmt(ln.quantity))
        _el(it, "PrecioUnitarioItem", fmt(ln.unit_price))
        _el(it, "MontoItem", fmt(ln.amount))

    if typ == 34 or doc.ref_encf:
        ref = _el(root, "InformacionReferencia")
        _el(ref, "NCFModificado", doc.ref_encf)
        _el(ref, "FechaNCFModificado", fdate(doc.ref_date))
        _el(ref, "CodigoModificacion", doc.ref_code)
        _opt(ref, "RazonModificacion", doc.ref_reason[:90])

    _el(root, "FechaHoraFirma", fdatetime(doc.signed_at or datetime.now()))
    return root


def build_rfce(doc: Ecf, security_code: str) -> etree._Element:
    """Resumen Factura de Consumo Electrónica, for E32 below RD$250,000 (RFCE 32 v1.0)."""
    if doc.ecf_type != 32:
        raise EcfValidationError("RFCE only applies to E32")
    t = doc.totals()
    root = etree.Element("RFCE")
    enc = _el(root, "Encabezado")
    _el(enc, "Version", "1.0")
    iddoc = _el(enc, "IdDoc")
    _el(iddoc, "TipoeCF", 32)
    _el(iddoc, "eNCF", doc.encf)
    _el(iddoc, "TipoIngresos", doc.income_type)
    _el(iddoc, "TipoPago", doc.payment_type)
    if doc.payment_forms:
        tabla = _el(iddoc, "TablaFormasPago")
        for forma, monto in doc.payment_forms[:7]:
            fp = _el(tabla, "FormaDePago")
            _el(fp, "FormaPago", forma)
            _el(fp, "MontoPago", fmt(monto))
    em = _el(enc, "Emisor")
    _el(em, "RNCEmisor", doc.issuer.rnc)
    _el(em, "RazonSocialEmisor", doc.issuer.legal_name[:150])
    _el(em, "FechaEmision", fdate(doc.issue_date))
    co = _el(enc, "Comprador")  # required by the XSD even for an anonymous consumer (all its children are optional)
    _opt(co, "RNCComprador", doc.buyer.doc)
    if not doc.buyer.doc:
        _opt(co, "IdentificadorExtranjero", doc.buyer.foreign_id[:20])
    _opt(co, "RazonSocialComprador", doc.buyer.name[:150])
    tot = _el(enc, "Totales")
    if t.taxed:
        _el(tot, "MontoGravadoTotal", fmt(t.taxed))
        _el(tot, "MontoGravadoI1", fmt(t.taxed))
    if t.exempt:
        _el(tot, "MontoExento", fmt(t.exempt))
    if t.taxed:
        _el(tot, "TotalITBIS", fmt(t.itbis))
        _el(tot, "TotalITBIS1", fmt(t.itbis))
    _el(tot, "MontoTotal", fmt(t.total))
    if t.non_billable:
        _el(tot, "MontoNoFacturable", fmt(t.non_billable))
    _el(enc, "CodigoSeguridadeCF", security_code)
    return root


def build_anecf(rnc: str, ranges: list[tuple[int, str, str]], at: datetime) -> etree._Element:
    """Anulación de e-NCF: ranges of (TipoeCF, desde, hasta) never used (ANECF v1.0)."""
    if not ranges or len(ranges) > 10:
        raise EcfValidationError("ANECF takes 1 to 10 ranges")
    count = lambda a, b: int(b[3:]) - int(a[3:]) + 1  # noqa: E731
    total = sum(count(a, b) for _, a, b in ranges)
    root = etree.Element("ANECF")
    enc = _el(root, "Encabezado")
    _el(enc, "Version", "1.0")
    _el(enc, "RncEmisor", rnc)
    _el(enc, "CantidadeNCFAnulados", total)
    _el(enc, "FechaHoraAnulacioneNCF", fdatetime(at))
    det = _el(root, "DetalleAnulacion")
    for n, (typ, a, b) in enumerate(ranges, 1):
        if not (valid_encf(a, typ) and valid_encf(b, typ)) or count(a, b) < 1:
            raise EcfValidationError(f"bad range {a}–{b}")
        an = _el(det, "Anulacion")
        _el(an, "NoLinea", n)
        _el(an, "TipoeCF", typ)
        sec = _el(_el(an, "TablaRangoSecuenciasAnuladaseNCF"), "Secuencias")
        _el(sec, "SecuenciaeNCFDesde", a)
        _el(sec, "SecuenciaeNCFHasta", b)
        _el(an, "CantidadeNCFAnulados", count(a, b))
    return root


def file_name(rnc: str, encf: str) -> str:
    """DGII naming standard for submitted XML: RNC + e-NCF (Descripción Técnica, Recepción de e-CF)."""
    return f"{rnc}{encf}.xml"


# ------------------------------------------------------------------------------------------------ QR (timbre)
def timbre_url(environment: str, doc: Ecf, total: Decimal, signed_at: datetime, security_code: str) -> str:
    """URL encoded in the QR of the printed copy (Representación Impresa)."""
    env = environment if environment in ENVIRONMENTS else "testecf"
    if doc.goes_to_rfce:
        return (f"https://fc.dgii.gov.do/{env}/consultatimbrefc?rncemisor={doc.issuer.rnc}&encf={doc.encf}"
                f"&montototal={fmt(total)}&codigoseguridad={quote(security_code, safe='')}")
    params = [("rncemisor", doc.issuer.rnc)]
    if doc.buyer.doc:
        params.append(("rnccomprador", doc.buyer.doc))
    params += [("encf", doc.encf), ("fechaemision", fdate(doc.issue_date)), ("montototal", fmt(total)),
               ("fechafirma", fdatetime(signed_at)), ("codigoseguridad", security_code)]
    query = "&".join(f"{k}={quote(v, safe='-:')}" for k, v in params)
    return f"https://ecf.dgii.gov.do/{env}/consultatimbre?{query}"
