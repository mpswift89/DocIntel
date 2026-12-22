"""Certificate trust for documents that arrive from other companies.

A valid XML signature only proves that the document was not altered. To know who signed it, the certificate must
come from one of the certification entities INDOTEL accredits. Their CA certificates go in a PEM bundle:
`DGII_TRUSTED_CA_FILE` (build it with scripts/fetch_indotel_cas.py). In production (`ecf`) the bundle is mandatory.
In TesteCF / CerteCF, DGII signs with test certificates that no public CA issued, so the result is only recorded.
Revocation (CRL / OCSP) is not checked.
"""

from __future__ import annotations

import datetime as dt
from functools import lru_cache
from pathlib import Path

from cargamesh_common.settings import get_settings
from cryptography import x509
from cryptography.exceptions import InvalidSignature


@lru_cache
def _bundle(path: str, mtime: float) -> tuple[x509.Certificate, ...]:
    return tuple(x509.load_pem_x509_certificates(Path(path).read_bytes()))


def trusted_cas() -> tuple[x509.Certificate, ...]:
    path = get_settings().dgii_trusted_ca_file
    return _bundle(path, Path(path).stat().st_mtime) if path and Path(path).is_file() else ()


def _is_ca(cert: x509.Certificate) -> bool:
    try:
        return cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except x509.ExtensionNotFound:
        return False


def issued_by_trusted_ca(cert: x509.Certificate, cas: tuple[x509.Certificate, ...], at: dt.datetime) -> bool:
    """INDOTEL's list names the issuing CAs themselves, so being issued by one of them is the whole check."""
    for ca in cas:
        if ca.subject != cert.issuer or not _is_ca(ca) or not ca.not_valid_before_utc <= at <= ca.not_valid_after_utc:
            continue
        try:
            cert.verify_directly_issued_by(ca)
            return True
        except (ValueError, TypeError, InvalidSignature):
            continue
    return False


def check(cert: x509.Certificate | None, environment: str) -> tuple[bool, str]:
    """(accept, note). Only production refuses an untrusted signer."""
    if cert is None:
        return False, "no certificate"
    now = dt.datetime.now(dt.UTC)
    if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
        return False, "certificate expired or not yet valid"
    if issued_by_trusted_ca(cert, trusted_cas(), now):
        return True, "trusted"
    if environment == "ecf":
        return False, "certificate not issued by a trusted certification entity"
    return True, f"untrusted certificate accepted in {environment}"
