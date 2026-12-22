"""XMLDSig enveloped signatures exactly as DGII's "Firmado de e-CF" describes them.

    CanonicalizationMethod  http://www.w3.org/TR/2001/REC-xml-c14n-20010315   (inclusive, no comments)
    SignatureMethod         http://www.w3.org/2001/04/xmldsig-more#rsa-sha256
    Reference URI=""        Transform: enveloped-signature only
    DigestMethod            http://www.w3.org/2001/04/xmlenc#sha256
    KeyInfo/X509Data/X509Certificate

Written by hand on lxml + cryptography, so the output matches DGII's template element for element. The tests verify
every signature with signxml, an independent XMLDSig implementation.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
from dataclasses import dataclass

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from lxml import etree

DS = "http://www.w3.org/2000/09/xmldsig#"
C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
ENVELOPED = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"
SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"

TEST_CERT_CN = "CARGAMESH TEST CERTIFICATE - NOT VALID FOR DGII"


class SigningError(Exception):
    pass


@dataclass(frozen=True)
class SignedXml:
    xml: bytes  # UTF-8 with declaration, no pretty-printing
    signature_value: str

    @property
    def security_code(self) -> str:
        """CódigoSeguridad: the first 6 characters of SignatureValue (DGII Descripción Técnica)."""
        return self.signature_value[:6]


def _c14n(el: etree._Element) -> bytes:
    return etree.tostring(el, method="c14n", exclusive=False, with_comments=False)


def _c14n_subtree(el: etree._Element) -> bytes:
    """Inclusive C14N of a non-root element (SignedInfo).

    lxml's subtree canonicalization can emit a spurious xmlns="" on descendants, so the element is re-rooted first.
    e-CF documents declare no namespaces of their own, so the only in-scope namespace is the XMLDSig default, which
    serializing the element carries with it.
    """
    return _c14n(etree.fromstring(etree.tostring(el)))


class Signer:
    def __init__(self, key: rsa.RSAPrivateKey, cert: x509.Certificate):
        self.key, self.cert = key, cert

    @classmethod
    def from_p12(cls, data: bytes, password: str | None) -> Signer:
        try:
            key, cert, _ = pkcs12.load_key_and_certificates(data, password.encode() if password else None)
        except ValueError as exc:
            raise SigningError(f"cannot open the certificate (.p12): {exc}") from None
        if not isinstance(key, rsa.RSAPrivateKey) or cert is None:
            raise SigningError("the .p12 must contain an RSA private key and its certificate")
        return cls(key, cert)

    @property
    def subject(self) -> str:
        return self.cert.subject.rfc4514_string()

    @property
    def not_after(self) -> dt.datetime:
        return self.cert.not_valid_after_utc

    @property
    def is_test(self) -> bool:
        return TEST_CERT_CN in self.subject

    def sign(self, xml: bytes | etree._Element) -> SignedXml:
        root = etree.fromstring(xml, etree.XMLParser(remove_blank_text=True)) if isinstance(xml, bytes) else xml
        if root.find(f"{{{DS}}}Signature") is not None:
            raise SigningError("document is already signed")
        if dt.datetime.now(dt.UTC) > self.not_after:
            raise SigningError("the signing certificate has expired")
        digest = base64.b64encode(hashlib.sha256(_c14n(root)).digest()).decode()

        E = lambda tag, parent=None, **attrs: (  # noqa: E731
            etree.SubElement(parent, f"{{{DS}}}{tag}", attrs) if parent is not None
            else etree.Element(f"{{{DS}}}{tag}", attrs, nsmap={None: DS}))
        sig = E("Signature")
        root.append(sig)  # appended first so SignedInfo is canonicalized in its final namespace context
        si = E("SignedInfo", sig)
        E("CanonicalizationMethod", si, Algorithm=C14N)
        E("SignatureMethod", si, Algorithm=RSA_SHA256)
        ref = E("Reference", si, URI="")
        E("Transform", E("Transforms", ref), Algorithm=ENVELOPED)
        E("DigestMethod", ref, Algorithm=SHA256)
        E("DigestValue", ref).text = digest
        value = base64.b64encode(self.key.sign(_c14n_subtree(si), padding.PKCS1v15(), hashes.SHA256())).decode()
        E("SignatureValue", sig).text = value
        E("X509Certificate", E("X509Data", E("KeyInfo", sig))).text = base64.b64encode(
            self.cert.public_bytes(serialization.Encoding.DER)).decode()
        out = etree.tostring(root, xml_declaration=True, encoding="utf-8")
        return SignedXml(out, value)


def verify(xml: bytes) -> tuple[bool, str, x509.Certificate | None]:
    """Check digest + signature of an enveloped DGII-style signature with the embedded certificate."""
    try:
        root = etree.fromstring(xml)
        sig = root.find(f"{{{DS}}}Signature")
        if sig is None:
            return False, "no Signature element", None
        cert_b64 = sig.findtext(f".//{{{DS}}}X509Certificate") or ""
        cert = x509.load_der_x509_certificate(base64.b64decode(cert_b64))
        si = sig.find(f"{{{DS}}}SignedInfo")
        digest_claimed = si.findtext(f".//{{{DS}}}DigestValue")
        value = base64.b64decode(sig.findtext(f"{{{DS}}}SignatureValue") or "")
        cert.public_key().verify(value, _c14n_subtree(si), padding.PKCS1v15(), hashes.SHA256())
        root.remove(sig)
        digest = base64.b64encode(hashlib.sha256(_c14n(root)).digest()).decode()
        if digest != digest_claimed:
            return False, "digest mismatch: document altered after signing", cert
        return True, "ok", cert
    except Exception as exc:  # noqa: BLE001 - any parse/crypto failure is an invalid signature
        return False, f"invalid signature: {type(exc).__name__}", None


def make_test_p12(password: str = "test-password", rnc: str = "000000000") -> bytes:
    """A self-signed certificate for development and the simulator. DGII will reject it."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, TEST_CERT_CN),
                      x509.NameAttribute(NameOID.SERIAL_NUMBER, rnc)])
    start = dt.datetime.now(dt.UTC) - dt.timedelta(days=1)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(start)
            .not_valid_after(start + dt.timedelta(days=3650)).sign(key, hashes.SHA256()))
    return pkcs12.serialize_key_and_certificates(
        b"cargamesh-test", key, cert, None, serialization.BestAvailableEncryption(password.encode()))
