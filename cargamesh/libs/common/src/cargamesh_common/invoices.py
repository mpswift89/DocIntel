"""Rule-based commercial-invoice parser (the zero-cost "rules" model of the LLM router).

Handles clean e-commerce invoices and messy OCR text: OCR digit confusions (T0TAL, 1O9.99,
S45.00), decimal commas (1.234,56), missing totals, discounts, US sales tax, shipping lines,
non-USD currencies, and ambiguous "qty x item $price" lines (resolved against the subtotal).

Customs value = transaction value of the goods in USD: items (or subtotal) minus discounts,
EXCLUDING US sales tax and shipping (synthetic simplified rule, documented in the tariff KB).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .domain import InvoiceLine, ParsedInvoice

_CURRENCY = r"US\$|USD|RD\$|DOP|EUR|€|£|GBP|CAD|C\$|\$"
_AMOUNT_RE = re.compile(
    rf"(?<![\w/.\-])(?P<neg>-)?\s?(?P<cur>{_CURRENCY})?\s?(?P<neg2>-)?(?P<num>\d{{1,3}}(?:[,.]\d{{3}})+(?:[.,]\d{{1,2}})?|\d+(?:[.,]\d{{1,2}})?)(?![\d])"
)
_QTY_PATTERNS = [
    re.compile(r"^\s*(\d{1,3})\s*[xX×*]\s+"),
    re.compile(r"\b(?:qty|quantity|cant(?:idad)?|cant\.)\s*[:=.]?\s*(\d{1,3})\b", re.I),
    re.compile(r"\b(\d{1,3})\s*(?:of:|pcs?\b|units?\b|unidades\b|uds?\b)", re.I),
    re.compile(r"^\s*(\d{1,3})\s{2,}(?=[A-Za-z])"),  # table rows only ("2    Item"), never "55 inch TV"
]
_UNIT_MARKER = re.compile(r"@|\beach\b|\bea\b|c/u|/ea|unit price|precio unit", re.I)

_KW = {
    "subtotal": re.compile(r"sub\s*-?\s*t[o0]ta\s*[l1]|item\(s\)\s*subtotal|merchandise", re.I),
    "discount": re.compile(r"d[i1l]sc[o0]unt|descuent[o0]|promo(tion)?|coupon|cup[oó]n|savings|ahorro", re.I),
    "tax": re.compile(r"\btax\b|\bt[a4]x\b|impuesto|\bivu\b|\bvat\b|\biva\b", re.I),
    "shipping": re.compile(r"shipping|env[ií]o|flete|delivery|freight|s\s*&\s*h", re.I),
    "total": re.compile(
        r"(grand|order|invoice)?\s*t[o0]ta\s*[l1]|total\s*a\s*pagar|amount\s*(due|paid)|importe\s*total", re.I
    ),
}
_NON_ITEM = re.compile(
    r"\b(visa|mastercard|master card|amex|discover|paypal|payment|pago|card ending|tarjeta|balance due|"
    r"change due|cambio|tendered|order date|invoice date|fecha|date:|phone\s*[:#]|tel[:.]|ship to|bill to|"
    r"address:|tracking\s*(#|no|number)|gift card|reward points|exchange rate)",
    re.I,
)
_MERCHANT_RE = re.compile(r"(?:sold by|vendido por|merchant|store|tienda|seller|vendor)\s*[:\-]\s*(.+)", re.I)
_INVOICE_NO_RE = re.compile(
    r"(?:order|invoice|factura|pedido|receipt)\s*(?:#|no\.?|number|n[uú]m(?:ero)?\.?)?\s*[:#]?\s*([A-Z0-9][A-Z0-9\-]{3,})",
    re.I,
)
_HEADER_WORDS = re.compile(r"^(invoice|receipt|factura|order (summary|confirmation)|commercial invoice)\b", re.I)


@dataclass
class _Line:
    description: str
    qty: int
    amounts: list[float]
    unit_marked: bool
    qty_explicit: bool


@dataclass
class _State:
    warnings: list[str] = field(default_factory=list)
    ocr_fixes: int = 0


def parse_amount(num: str) -> float:
    num = num.strip()
    if "," in num and "." in num:
        if num.rfind(",") > num.rfind("."):
            num = num.replace(".", "").replace(",", ".")
        else:
            num = num.replace(",", "")
    elif "," in num:
        num = num.replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+", num) else num.replace(",", ".")
    elif "." in num and re.fullmatch(r"\d{1,3}(\.\d{3})+", num):
        num = num.replace(".", "")
    return float(num)


def _fix_ocr(line: str, state: _State) -> str:
    fixed = re.sub(r"(?<=\d)[Oo](?=[\d.,])|(?<=[\d.,])[Oo](?=\d)|(?<=[$\s])[Oo](?=[.,]\d\d)", "0", line)
    fixed = re.sub(r"(?<=\d)[lI](?=[\d.,])|(?<=[\d.,])[lI](?=\d)", "1", fixed)
    fixed = re.sub(r"(?<![A-Za-z])S(?=\d+[.,]\d\d)", "$", fixed)
    if fixed != line:
        state.ocr_fixes += 1
    return fixed


def _amounts(line: str) -> list[tuple[float, bool, int, int]]:
    """Return (value, negative, start, end) for every money amount on a line."""
    out = []
    for m in _AMOUNT_RE.finditer(line):
        num = m.group("num")
        has_cur = bool(m.group("cur"))
        decimals = re.search(r"[.,](\d{1,2})$", num)
        is_money = has_cur or (decimals is not None and len(decimals.group(1)) == 2)
        if not is_money:
            continue
        value = parse_amount(num)
        negative = bool(m.group("neg") or m.group("neg2")) or bool(
            re.search(r"\(\s*$", line[: m.start()]) and ")" in line[m.end() : m.end() + 2]
        )
        out.append((value, negative, m.start(), m.end()))
    return out


def _detect_currency(text: str) -> str:
    if re.search(r"€|\bEUR\b", text):
        return "EUR"
    if re.search(r"£|\bGBP\b", text):
        return "GBP"
    if re.search(r"\bCAD\b|C\$", text):
        return "CAD"
    if re.search(r"RD\$|\bDOP\b", text):
        return "DOP"
    return "USD"


def _parse_item(line: str, amounts: list[tuple[float, bool, int, int]]) -> _Line | None:
    qty, qty_explicit = 1, False
    if len(amounts) >= 2:
        # table rows "<qty> <desc> <unit> <total>" or "<desc> <qty> <unit> <total>": accept a qty candidate only
        # if qty x unit == total, so model numbers ("Revolution 7", "iPhone 15") are never read as quantities
        unit, total = amounts[-2][0], amounts[-1][0]
        lead = re.match(r"^\s*(\d{1,3})\s+(?=\S)", line)
        trail = re.search(r"(?:^|\s)(\d{1,3})\s+$", line[: amounts[-2][2]])
        for m in (lead, trail):
            if m and abs(int(m.group(1)) * unit - total) <= 0.02:
                qty, qty_explicit = max(1, int(m.group(1))), True
                line = line[: m.start(1)] + " " * len(m.group(1)) + line[m.end(1):]
                break
        else:
            if lead and int(lead.group(1)) >= 1 and unit and abs(total / unit - round(total / unit)) < 0.01:
                qty_explicit = True  # leading number disagrees with unit/total: trust the arithmetic
                qty = max(1, round(total / unit))
                line = line[: lead.start(1)] + " " * len(lead.group(1)) + line[lead.end(1):]
    if not qty_explicit:
        for pattern in _QTY_PATTERNS:
            m = pattern.search(line)
            if m:
                qty, qty_explicit = max(1, int(m.group(1))), True
                break
    desc = line
    for _, _, start, end in reversed(amounts):
        desc = desc[:start] + " " + desc[end:]
    desc = re.sub(r"^\s*\d{1,3}\s*[xX×*]\s+", " ", desc)
    desc = re.sub(r"\b(?:qty|quantity|cant(?:idad)?|cant\.)\s*[:=.]?\s*\d{1,3}\b", " ", desc, flags=re.I)
    desc = re.sub(r"\b\d{1,3}\s*(?:of:|pcs?\b|units?\b|unidades\b|uds?\b)", " ", desc, flags=re.I)
    desc = re.sub(r"^\s*\d{1,3}\s{2,}(?=[A-Za-z])", " ", desc)
    desc = re.sub(r"\b(item|price|precio|unit|total|amount|importe|each|ea|c/u|desc(ription)?)\b\s*:?", " ", desc, flags=re.I)
    desc = re.sub(r"[|@*_=•·]+|\.{2,}|\s-\s", " ", desc)
    desc = re.sub(r"(?:US\$|USD|RD\$|DOP|EUR|GBP|CAD|C\$)(?![A-Za-z])|[€£$]", " ", desc)
    desc = re.sub(r"\s{2,}", " ", desc).strip(" :-–,;")
    if len(re.findall(r"[A-Za-zÁÉÍÓÚáéíóúñÑ]", desc)) < 3:
        return None
    return _Line(
        description=desc,
        qty=qty,
        amounts=[a for a, *_ in amounts],
        unit_marked=bool(_UNIT_MARKER.search(line)),
        qty_explicit=qty_explicit,
    )


def _resolve_lines(raw: list[_Line], target: float | None, state: _State) -> list[InvoiceLine]:
    """Turn raw item lines into InvoiceLines; single-amount qty>1 lines are ambiguous
    (unit price vs. line total) and are resolved against the subtotal when possible."""
    fixed: list[InvoiceLine] = []
    ambiguous: list[tuple[int, _Line]] = []
    for line in raw:
        if len(line.amounts) >= 2:
            unit, total = line.amounts[-2], line.amounts[-1]
            qty = line.qty
            if not line.qty_explicit and unit > 0:
                qty = max(1, round(total / unit))
            fixed.append(InvoiceLine(description=line.description, qty=qty, unit_price=unit, line_total=total))
        elif line.qty > 1 and not line.unit_marked:
            ambiguous.append((len(fixed), line))
            fixed.append(InvoiceLine(description=line.description, qty=line.qty, line_total=line.amounts[0]))
        else:
            amount = line.amounts[0]
            total = round(amount * line.qty, 2) if line.unit_marked else amount
            fixed.append(
                InvoiceLine(description=line.description, qty=line.qty, unit_price=amount if line.unit_marked else None, line_total=total)
            )
    if not ambiguous:
        return fixed

    as_total = sum(line.line_total for line in fixed)
    as_unit = as_total + sum(line.amounts[0] * (line.qty - 1) for _, line in ambiguous)
    use_unit = False
    if target is not None:
        if abs(as_unit - target) <= 0.02 and abs(as_total - target) > 0.02:
            use_unit = True
        elif abs(as_total - target) > 0.02:
            state.warnings.append("ambiguous qty/price lines do not reconcile with subtotal")
    else:
        state.warnings.append("ambiguous qty/price lines; assumed amounts are line totals")
    if use_unit:
        for idx, line in ambiguous:
            fixed[idx] = InvoiceLine(
                description=line.description,
                qty=line.qty,
                unit_price=line.amounts[0],
                line_total=round(line.amounts[0] * line.qty, 2),
            )
    return fixed


def parse_invoice_text(text: str | None) -> ParsedInvoice:
    if not text or not text.strip():
        return ParsedInvoice(confidence=0.0, warnings=["empty invoice"])
    state = _State()
    currency = _detect_currency(text)
    merchant, invoice_no = "", ""
    summary: dict[str, float] = {}
    raw_items: list[_Line] = []

    lines = [ln.rstrip() for ln in text.splitlines()]
    for idx, original in enumerate(lines):
        line = _fix_ocr(original, state).strip()
        if not line:
            continue
        if not merchant:
            m = _MERCHANT_RE.search(line)
            if m:
                merchant = m.group(1).strip()
        if not invoice_no:
            m = _INVOICE_NO_RE.search(line)
            if m and re.search(r"\d", m.group(1)):
                invoice_no = m.group(1)
        amounts = _amounts(line)
        if not amounts:
            continue

        key = None
        if _KW["subtotal"].search(line):
            key = "subtotal"
        elif _KW["discount"].search(line):
            key = "discount"
        elif _KW["shipping"].search(line):
            key = "shipping"
        elif _KW["tax"].search(line):
            key = "tax"
        elif _KW["total"].search(line):
            key = "total"
        if key:
            value = amounts[-1][0]
            if key in ("subtotal", "total") and key in summary:
                continue  # keep the first occurrence (later ones are usually payment echoes)
            summary[key] = summary.get(key, 0.0) + value if key in ("discount", "tax", "shipping") else value
            continue
        if _NON_ITEM.search(line):
            continue
        item = _parse_item(line, amounts)
        if item is None and idx > 0:
            # OCR often splits "description" and "qty price" across two lines
            prev = lines[idx - 1].strip()
            if prev and not _amounts(prev) and not _HEADER_WORDS.search(prev) and not _NON_ITEM.search(prev):
                item = _parse_item(prev + "  " + line, _amounts(prev + "  " + line))
        if item is not None:
            if item.amounts and amounts[-1][1]:  # negative amount on an item-looking line => discount
                summary["discount"] = summary.get("discount", 0.0) + abs(amounts[-1][0])
                continue
            raw_items.append(item)

    if not merchant:
        for ln in lines:
            s = ln.strip()
            if s and re.search(r"[A-Za-z]{3}", s) and not _HEADER_WORDS.search(s) and not _amounts(s):
                merchant = s[:60]
                break

    subtotal = summary.get("subtotal")
    discount = abs(summary.get("discount", 0.0))
    tax = summary.get("tax", 0.0)
    shipping = summary.get("shipping", 0.0)
    total = summary.get("total")

    target = subtotal
    if target is None and total is not None:
        target = round(total - tax - shipping + discount, 2)
    items = _resolve_lines(raw_items, target, state)
    items_sum = round(sum(i.line_total for i in items), 2)

    confidence = 0.35
    goods: float | None
    if subtotal is not None:
        goods = subtotal
        if items:
            if abs(items_sum - subtotal) <= 0.02:
                confidence += 0.3
            else:
                state.warnings.append(f"items sum {items_sum:.2f} != subtotal {subtotal:.2f}")
                confidence -= 0.15
                goods = max(subtotal, items_sum)
        else:
            confidence += 0.1
    elif items:
        goods = items_sum
        confidence += 0.15
        if total is not None:
            if abs(items_sum - discount + tax + shipping - total) <= 0.05:
                confidence += 0.2
            else:
                state.warnings.append("items do not reconcile with total")
                confidence -= 0.15
    elif total is not None:
        goods = round(total - tax - shipping + discount, 2)
        state.warnings.append("goods value derived from total (no line items)")
        confidence += 0.05
    else:
        goods = None
        state.warnings.append("no amounts found")
        confidence = 0.05

    if total is not None and subtotal is not None:
        expected = round(subtotal - discount + tax + shipping, 2)
        gap = round(total - expected, 2)
        if abs(gap) <= 0.05:
            confidence += 0.15
        elif "tax" not in summary and 0 < gap <= 0.15 * max(subtotal, 1):
            # receipts often fold sales tax into the total without a tax line: plausible implied tax
            tax = gap
            state.warnings.append(f"implied tax {gap:.2f} (no tax line)")
            confidence += 0.05
        else:
            state.warnings.append(f"totals do not reconcile (expected {expected:.2f}, got {total:.2f})")
            confidence -= 0.2
    if merchant:
        confidence += 0.05
    if state.ocr_fixes:
        state.warnings.append(f"{state.ocr_fixes} OCR correction(s) applied")
        confidence -= 0.03 * min(state.ocr_fixes, 3)

    from .rules import load_tariff_rules  # local import to avoid a cycle

    fx = load_tariff_rules().fx_to_usd.get(currency, 1.0)
    customs_value = None
    if goods is not None:
        customs_value = round(max(goods - discount, 0.0) * fx, 2)
    if currency != "USD":
        state.warnings.append(f"currency {currency} converted to USD at {fx}")

    return ParsedInvoice(
        merchant=merchant,
        invoice_no=invoice_no,
        currency=currency,
        fx_to_usd=fx,
        lines=items,
        subtotal=subtotal,
        discount=discount,
        tax=tax,
        shipping=shipping,
        total=total,
        customs_value_usd=customs_value,
        confidence=round(max(0.0, min(confidence, 0.99)), 2),
        warnings=state.warnings,
        parser="rules",
    )
