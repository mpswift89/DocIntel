"""Carrier detection and consignee-label parsing for Miami warehouse scans."""

from __future__ import annotations

import re

_CARRIER_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ups", re.compile(r"^1Z[0-9A-Z]{16}$")),
    ("amazon", re.compile(r"^TBA\d{12}$")),
    ("usps", re.compile(r"^(94|93|92|95)\d{20}$")),
    ("usps", re.compile(r"^[A-Z]{2}\d{9}US$")),
    ("fedex", re.compile(r"^(\d{12}|\d{15})$")),
    ("dhl", re.compile(r"^(JD\d{18}|\d{10})$")),
]


def normalize_tracking(raw: str) -> str:
    return re.sub(r"[\s\-]", "", (raw or "").upper())


def detect_carrier(tracking: str) -> str:
    t = normalize_tracking(tracking)
    for name, pattern in _CARRIER_PATTERNS:
        if pattern.match(t):
            return name
    return "unknown"


_CASILLERO = re.compile(r"\b([A-Z]{2,3})\s*[-_ ]?\s*(\d{4,6})\b")


def extract_casillero(label: str, known_prefixes: list[str] | None = None) -> str | None:
    """Pull a mailbox id such as 'RA-10234' out of a messy consignee label.

    Warehouse labels look like 'RA 10234 MARIA PEREZ', 'ATTN: ra-10234', 'Suite RA10234'.
    """
    if not label:
        return None
    text = label.upper().replace("#", " ")
    for match in _CASILLERO.finditer(text):
        prefix, number = match.group(1), match.group(2)
        if known_prefixes and prefix not in known_prefixes:
            continue
        return f"{prefix}-{number}"
    return None
