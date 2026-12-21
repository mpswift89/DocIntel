"""Deterministic value normalization: money, percentages, dates, currency and text.

The LLM copies values *as printed*; everything here turns those strings into exact
typed values. Keeping this out of the model means the math verifier and the
grounding checker work from the same, reproducible numbers.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation

CENT = Decimal("0.01")

# ---------------------------------------------------------------------------------
# Numbers and money
# ---------------------------------------------------------------------------------

_DASHES = "-\u2212\u2013\u2014"  # hyphen, minus, en dash, em dash
_OCR_DIGIT_MAP = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "|": "1"})
_GROUP_SPACE_RE = re.compile(r"(?<=\d)[ \u00a0\u202f'](?=\d{3}(?!\d))")
_NUM_CORE_RE = re.compile(r"\d[\d.,]*")
# Candidate numeric tokens inside a line of text (used by grounding). Letters that
# OCR commonly confuses with digits are allowed *inside* a token that starts and
# ends with a digit.
NUMBER_TOKEN_RE = re.compile(r"\d(?:[\d.,]|[OolI|](?=[\d.,OolI|]*\d))*\d|\d")


def fix_ocr_digits(token: str) -> str:
    """Map O->0, l/I/|->1 inside a token that is mostly digits ("1,2O4.0O" -> "1,204.00")."""
    alnum = [c for c in token if c.isalnum() or c == "|"]
    if not alnum:
        return token
    digits = sum(c.isdigit() for c in alnum)
    if digits >= 2 and digits / len(alnum) >= 0.6:
        return token.translate(_OCR_DIGIT_MAP)
    return token


def parse_amount(text: str | None, decimal_hint: str = ".") -> Decimal | None:
    """Parse a printed amount: "$1,234.50", "1.234,50 €", "(12.00)", "RD$ 3,540.00", "1'234.50".

    ``decimal_hint`` resolves the one ambiguous case: a single separator followed by
    exactly three digits ("1,234" / "1.234"). With hint "." the comma is a thousands
    separator; with hint "," the dot is.
    """
    if text is None:
        return None
    t = unicodedata.normalize("NFKC", str(text)).strip()
    if not t:
        return None
    t = fix_ocr_digits(t)
    first = re.search(r"\d", t)
    if not first:
        return None
    prefix, rest = t[: first.start()], t[first.start() :]
    negative = (
        any(ch in prefix for ch in _DASHES)
        or ("(" in prefix and ")" in rest)
        or rest.rstrip().endswith(tuple(_DASHES))
        or rest.rstrip().upper().endswith(" CR")
    )
    core_src = _GROUP_SPACE_RE.sub("", rest)
    m = _NUM_CORE_RE.match(core_src)
    if not m:
        return None
    num = m.group(0).rstrip(".,")
    dots, commas = num.count("."), num.count(",")
    dec: str | None
    if dots and commas:
        dec = "." if num.rfind(".") > num.rfind(",") else ","
    elif dots or commas:
        sep = "." if dots else ","
        after = len(num) - num.rfind(sep) - 1
        if dots + commas > 1:
            dec = None  # repeated separator => thousands grouping
        elif after == 3:
            dec = sep if decimal_hint == sep else None
        else:
            dec = sep
    else:
        dec = None
    if dec:
        thousands = "," if dec == "." else "."
        num = num.replace(thousands, "").replace(dec, ".")
    else:
        num = num.replace(",", "").replace(".", "")
    try:
        value = Decimal(num)
    except InvalidOperation:
        return None
    return -value if negative else value


def parse_percent(text: str | None, decimal_hint: str = ".") -> Decimal | None:
    if text is None:
        return None
    return parse_amount(str(text).replace("%", " "), decimal_hint)


def find_numbers(text: str, decimal_hint: str = ".") -> list[tuple[int, int, Decimal]]:
    """All numeric tokens in ``text`` as (start, end, value)."""
    out: list[tuple[int, int, Decimal]] = []
    for m in NUMBER_TOKEN_RE.finditer(text):
        value = parse_amount(m.group(0), decimal_hint)
        if value is not None:
            out.append((m.start(), m.end(), value))
    return out


def infer_decimal_separator(texts: list[str]) -> str:
    """Guess the document's decimal separator from amounts like 12,50 vs 12.50."""
    comma = dot = 0
    for t in texts:
        comma += len(re.findall(r"\d,\d{2}(?![\d.,])", t))
        dot += len(re.findall(r"\d\.\d{2}(?![\d.,])", t))
    return "," if comma > dot else "."


def money_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return str(value.quantize(CENT))


def number_str(value: Decimal | None) -> str | None:
    """Canonical string for quantities/rates: no exponent, no trailing zeros."""
    if value is None:
        return None
    s = format(value.normalize(), "f")
    return s if s != "-0" else "0"


# ---------------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------------

MONTHS: dict[str, int] = {
    "jan": 1, "january": 1, "ene": 1, "enero": 1,
    "feb": 2, "february": 2, "febrero": 2,
    "mar": 3, "march": 3, "marzo": 3,
    "apr": 4, "april": 4, "abr": 4, "abril": 4,
    "may": 5, "mayo": 5,
    "jun": 6, "june": 6, "junio": 6,
    "jul": 7, "july": 7, "julio": 7,
    "aug": 8, "august": 8, "ago": 8, "agosto": 8,
    "sep": 9, "sept": 9, "september": 9, "septiembre": 9, "setiembre": 9,
    "oct": 10, "october": 10, "octubre": 10,
    "nov": 11, "november": 11, "noviembre": 11,
    "dec": 12, "december": 12, "dic": 12, "diciembre": 12,
}  # fmt: skip
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
_DATE_RES: list[tuple[str, re.Pattern[str]]] = [
    ("iso", re.compile(r"(?<!\d)(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})(?!\d)")),
    ("numeric", re.compile(r"(?<!\d)(?P<a>\d{1,2})[-/.](?P<b>\d{1,2})[-/.](?P<y>\d{4}|\d{2})(?!\d)")),
    (
        "month_first",
        re.compile(
            rf"(?<![a-z])(?P<mon>{_MON})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y>\d{{4}})(?!\d)",
            re.IGNORECASE,
        ),
    ),
    (
        "day_first",
        re.compile(
            rf"(?<!\d)(?P<d>\d{{1,2}})(?:st|nd|rd|th)?[\s\-/.]+(?:de\s+)?(?P<mon>{_MON})(?![a-z])\.?"
            rf"[\s\-/.,]+(?:de\s+|del\s+)?(?P<y>\d{{4}}|\d{{2}})(?!\d)",
            re.IGNORECASE,
        ),
    ),
]


def _year(y: str) -> int:
    n = int(y)
    if len(y) == 2:
        n += 2000 if n < 70 else 1900
    return n


def find_dates(text: str, order: str = "MDY") -> list[tuple[int, int, date]]:
    """All dates in ``text`` as (start, end, date). Ambiguous 03/04/2026 uses ``order``."""
    out: list[tuple[int, int, date]] = []
    taken: list[tuple[int, int]] = []
    t = unicodedata.normalize("NFKC", text)
    for kind, rx in _DATE_RES:
        for m in rx.finditer(t):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            g = m.groupdict()
            try:
                if kind == "iso":
                    d = date(int(g["y"]), int(g["m"]), int(g["d"]))
                elif kind == "numeric":
                    a, b, y = int(g["a"]), int(g["b"]), _year(g["y"])
                    if a > 12 >= b:
                        d = date(y, b, a)
                    elif b > 12 >= a:
                        d = date(y, a, b)
                    elif order == "DMY":
                        d = date(y, b, a)
                    else:
                        d = date(y, a, b)
                else:
                    d = date(_year(g["y"]), MONTHS[g["mon"].lower()], int(g["d"]))
            except (ValueError, KeyError):
                continue
            out.append((m.start(), m.end(), d))
            taken.append((m.start(), m.end()))
    return sorted(out)


def parse_date(text: str | None, order: str = "MDY") -> date | None:
    if not text:
        return None
    found = find_dates(str(text), order)
    return found[0][2] if found else None


# ---------------------------------------------------------------------------------
# Currency
# ---------------------------------------------------------------------------------

ISO_CURRENCIES = {
    "USD", "EUR", "GBP", "DOP", "CAD", "MXN", "JPY", "CHF", "COP", "ARS", "CLP", "PEN", "BRL", "AUD",
}  # fmt: skip
_SYMBOLS: list[tuple[str, str | None]] = [
    ("RD$", "DOP"),
    ("US$", "USD"),
    ("CA$", "CAD"),
    ("MX$", "MXN"),
    ("€", "EUR"),
    ("£", "GBP"),
    ("¥", "JPY"),
    ("$", None),  # resolved by Settings.dollar_currency
]
_NAMES = {"DOLLAR": "USD", "DOLLARS": "USD", "EURO": "EUR", "EUROS": "EUR", "POUNDS": "GBP"}
_CODE_RE = re.compile(r"(?<![A-Z])([A-Z]{3})(?![A-Z])")


def find_currencies(text: str, dollar_currency: str = "USD") -> list[tuple[int, int, str]]:
    """Currency mentions in ``text`` as (start, end, ISO code)."""
    t = unicodedata.normalize("NFKC", text)
    up = t.upper()
    out: list[tuple[int, int, str]] = []
    taken: list[tuple[int, int]] = []
    for sym, code in _SYMBOLS:
        start = 0
        while (i := up.find(sym, start)) >= 0:
            span = (i, i + len(sym))
            start = i + len(sym)
            if any(span[0] < e and s < span[1] for s, e in taken):
                continue
            out.append((span[0], span[1], code or dollar_currency))
            taken.append(span)
    for m in _CODE_RE.finditer(up):
        if m.group(1) in ISO_CURRENCIES:
            out.append((m.start(), m.end(), m.group(1)))
    for word, code in _NAMES.items():
        for m in re.finditer(rf"(?<![A-Z]){word}(?![A-Z])", up):
            out.append((m.start(), m.end(), code))
    return sorted(out)


def normalize_currency(text: str | None, dollar_currency: str = "USD") -> str | None:
    if not text:
        return None
    found = find_currencies(text, dollar_currency)
    return found[0][2] if found else None


# ---------------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------------

_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


def norm_text(text: str | None) -> str:
    """Loose comparison form: NFKC, casefold, punctuation -> space, collapsed whitespace."""
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", text).translate(_QUOTES).casefold()
    t = re.sub(r"[^\w&]+", " ", t)
    return " ".join(t.split())
