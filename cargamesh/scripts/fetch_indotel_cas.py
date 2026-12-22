"""Build the PEM bundle of Dominican certification entities from INDOTEL's public trust list (TSL).

    uv run python scripts/fetch_indotel_cas.py data/dgii/indotel-cas.pem
    DGII_TRUSTED_CA_FILE=data/dgii/indotel-cas.pem

Only services that issue certificates (CA/QC) and are currently granted are kept. Every certificate is listed with its
fingerprint: compare them with https://tsl.indotel.gob.do/ before trusting the bundle in production, because this script
checks the download's TLS connection but not the list's own signature. Run it again every few months.
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from lxml import etree

URL = "https://applin.indotel.gob.do/tsl/tsl.xml"
NS = {"t": "http://uri.etsi.org/02231/v2#"}


def certificates(tsl: bytes) -> list[x509.Certificate]:
    root = etree.fromstring(tsl, etree.XMLParser(resolve_entities=False, no_network=True))
    found: dict[bytes, x509.Certificate] = {}
    for info in root.iterfind(".//t:TSPService/t:ServiceInformation", NS):
        kind = info.findtext("t:ServiceTypeIdentifier", "", NS)
        status = info.findtext("t:ServiceStatus", "", NS).strip().lower()
        if not kind.endswith("/CA/QC") or not status.endswith("granted"):
            continue
        for el in info.iterfind(".//t:X509Certificate", NS):
            text = "".join((el.text or "").split())
            if text:
                cert = x509.load_der_x509_certificate(base64.b64decode(text))
                found[cert.fingerprint(hashes.SHA256())] = cert
    return list(found.values())


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    certs = certificates(httpx.get(URL, timeout=60).raise_for_status().content)
    if not certs:
        print("no granted CA certificates found: the list's format may have changed", file=sys.stderr)
        return 1
    for c in certs:
        print(f"{c.not_valid_after_utc:%Y-%m-%d}  {c.fingerprint(hashes.SHA256()).hex()[:32]}  "
              f"{c.subject.rfc4514_string()[:110]}")
    out = Path(sys.argv[1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"".join(c.public_bytes(serialization.Encoding.PEM) for c in certs))
    print(f"{len(certs)} certificates → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
