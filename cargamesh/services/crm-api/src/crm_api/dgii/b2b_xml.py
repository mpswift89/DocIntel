"""Documents exchanged directly between electronic issuers: ARECF (acknowledgment) and ACECF (commercial approval).

Also the safe parser for XML that arrives from the internet. Pure functions: no database, no network.
Field order and codes come from the ARECF and ACECF XSDs (docs/dgii/ECF_SPEC_NOTES.md §9).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from lxml import etree

from .ecf_xml import fdate, fdatetime, fmt, money
from .signing import DS

# ARECF CodigoMotivoNoRecibido
SPEC_ERROR, SIGNATURE_ERROR, DUPLICATE, WRONG_BUYER = 1, 2, 3, 4
MOTIVOS = {SPEC_ERROR: "Error de especificación", SIGNATURE_ERROR: "Error de firma digital",
           DUPLICATE: "Envío duplicado", WRONG_BUYER: "RNC comprador no corresponde"}
APPROVED, REJECTED = 1, 2  # ACECF Estado


class BadXml(ValueError):
    """The upload cannot be read as one of DGII's documents at all."""


def safe_parse(data: bytes) -> etree._Element:
    """Parse untrusted XML: no DTDs, no entities, no network, and exactly one direct Signature.

    The single-signature rule blocks signature wrapping, where a valid signature over one document is smuggled into
    another one. `signing.verify` then checks that signature over the whole document.
    """
    data = data.removeprefix(b"\xef\xbb\xbf").strip()
    try:
        root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                                                      huge_tree=False))
    except (etree.XMLSyntaxError, ValueError) as exc:
        raise BadXml(f"not well-formed XML: {exc}") from None
    if root.getroottree().docinfo.doctype:
        raise BadXml("DOCTYPE is not allowed")
    sigs = root.findall(f".//{{{DS}}}Signature")
    if len(sigs) > 1 or (sigs and sigs[0].getparent() is not root):
        raise BadXml("exactly one Signature, as a child of the root, is allowed")
    return root


def _el(parent: etree._Element, tag: str, text: object) -> None:
    etree.SubElement(parent, tag).text = str(text)


def parse_date(value: str | None) -> date:
    try:
        return datetime.strptime((value or "").strip(), "%d-%m-%Y").date()
    except ValueError:
        raise BadXml(f"bad date {value!r}") from None


def dec(value: str | None) -> Decimal:
    try:
        return money((value or "0").strip() or "0")
    except InvalidOperation:
        raise BadXml(f"bad amount {value!r}") from None


@dataclass(frozen=True)
class IncomingEcf:
    """What the CRM keeps from a supplier's e-CF. Amounts are in DOP and exclude ITBIS."""

    ecf_type: int
    encf: str
    issuer_rnc: str
    issuer_name: str
    buyer_rnc: str
    issue_date: date
    services: Decimal
    goods: Decimal
    itbis: Decimal
    isc: Decimal
    total: Decimal
    ncf_modified: str
    lines: list[dict[str, str]]


def read_ecf(root: etree._Element) -> IncomingEcf:
    t = lambda path: (root.findtext(path) or "").strip()  # noqa: E731
    net = dec(t("Encabezado/Totales/MontoGravadoTotal")) + dec(t("Encabezado/Totales/MontoExento"))
    items = [(i.findtext("IndicadorBienoServicio") == "1", dec(i.findtext("MontoItem")), i)
             for i in root.iter("Item")]
    # Item amounts may include ITBIS (IndicadorMontoGravado=1), so the net total is split by the items' proportions.
    gross = sum((a for _, a, _ in items), Decimal(0))
    goods_gross = sum((a for is_good, a, _ in items if is_good), Decimal(0))
    goods = money(net * goods_gross / gross) if gross else Decimal("0.00")
    return IncomingEcf(
        ecf_type=int(t("Encabezado/IdDoc/TipoeCF") or 0), encf=t("Encabezado/IdDoc/eNCF"),
        issuer_rnc=t("Encabezado/Emisor/RNCEmisor"), issuer_name=t("Encabezado/Emisor/RazonSocialEmisor"),
        buyer_rnc=t("Encabezado/Comprador/RNCComprador"), issue_date=parse_date(t("Encabezado/Emisor/FechaEmision")),
        services=money(net - goods), goods=goods, itbis=dec(t("Encabezado/Totales/TotalITBIS")),
        isc=dec(t("Encabezado/Totales/MontoImpuestoAdicional")), total=dec(t("Encabezado/Totales/MontoTotal")),
        ncf_modified=t("InformacionReferencia/NCFModificado"),
        lines=[{"name": i.findtext("NombreItem") or "", "quantity": i.findtext("CantidadItem") or "1",
                "amount": fmt(a)} for _, a, i in items[:200]])


def build_arecf(issuer_rnc: str, buyer_rnc: str, encf: str, at: datetime, motivo: int | None = None) -> etree._Element:
    root = etree.Element("ARECF")
    det = etree.SubElement(root, "DetalleAcusedeRecibo")
    _el(det, "Version", "1.0")
    _el(det, "RNCEmisor", issuer_rnc)
    _el(det, "RNCComprador", buyer_rnc)
    _el(det, "eNCF", encf)
    _el(det, "Estado", 0 if motivo is None else 1)
    if motivo is not None:
        _el(det, "CodigoMotivoNoRecibido", motivo)
    _el(det, "FechaHoraAcuseRecibo", fdatetime(at))
    return root


def build_acecf(issuer_rnc: str, encf: str, issue_date: date, total: Decimal, buyer_rnc: str, at: datetime, *,
                approve: bool, reason: str = "") -> etree._Element:
    if not approve and not reason.strip():
        raise ValueError("a commercial rejection needs a reason")
    root = etree.Element("ACECF")
    det = etree.SubElement(root, "DetalleAprobacionComercial")
    _el(det, "Version", "1.0")
    _el(det, "RNCEmisor", issuer_rnc)
    _el(det, "eNCF", encf)
    _el(det, "FechaEmision", fdate(issue_date))
    _el(det, "MontoTotal", fmt(total))
    _el(det, "RNCComprador", buyer_rnc)
    _el(det, "Estado", APPROVED if approve else REJECTED)
    if not approve:
        _el(det, "DetalleMotivoRechazo", reason.strip()[:250])
    _el(det, "FechaHoraAprobacionComercial", fdatetime(at))
    return root


@dataclass(frozen=True)
class IncomingApproval:
    issuer_rnc: str
    encf: str
    buyer_rnc: str
    total: Decimal
    approved: bool
    reason: str


def read_acecf(root: etree._Element) -> IncomingApproval:
    t = lambda tag: (root.findtext(f"DetalleAprobacionComercial/{tag}") or "").strip()  # noqa: E731
    return IncomingApproval(issuer_rnc=t("RNCEmisor"), encf=t("eNCF"), buyer_rnc=t("RNCComprador"),
                            total=dec(t("MontoTotal")), approved=t("Estado") == str(APPROVED),
                            reason=t("DetalleMotivoRechazo"))
