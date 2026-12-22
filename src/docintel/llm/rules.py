"""Deterministic regex baseline that implements the LLM interface.

It reads the numbered lines (``LLMRequest.document``) instead of the prompt, and
returns JSON in exactly the extraction schema, so the rest of the pipeline cannot tell
it apart from a model. Uses:
  * CI: the whole pipeline (grounding, math, routing, API, eval) runs with no model.
  * Eval baseline: an LLM has to beat this to be worth its latency/cost.
  * Degraded mode: DOCINTEL_LLM_PROVIDER=rules when no model is reachable.

It is deliberately conservative: vendor names it is unsure of get "low" confidence,
so its documents go to review instead of being auto-approved with a guess.
"""

from __future__ import annotations

import re
import time

from docintel.extract.normalize import NUMBER_TOKEN_RE, find_currencies, find_dates
from docintel.fields import FIELD_NAMES
from docintel.llm.base import LLMProvider, LLMRequest, LLMResponse, Tier
from docintel.models import Line

_AMT = r"-?(?:RD\$|US\$|[$€£])?\s?-?\d[\d.,]*\d(?:\s?(?:EUR|USD|DOP))?|\d"
MONEY_RE = re.compile(r"(?:RD\$|US\$|[$€£])?\s?" + _AMT)
LABELS: list[tuple[str, re.Pattern[str]]] = [
    ("subtotal", re.compile(r"\bsub\s*-?\s*total\b", re.I)),
    ("discount", re.compile(r"\b(discount|descuento)\b", re.I)),
    ("shipping", re.compile(r"\b(shipping|freight|delivery|env[ií]o)\b", re.I)),
    ("tax_amount", re.compile(r"\b(tax|vat|iva|itbis|gst|igv)\b", re.I)),
    ("total", re.compile(r"\b(total|amount due|balance due)\b", re.I)),
]
NUMBER_RES = [
    re.compile(
        r"\b(?:invoice|receipt|factura|recibo)\s*(?:no\.?|number|num\.?|#|nr\.?)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/.]{2,})",
        re.I,
    ),
    re.compile(r"(?:^|\s)(?:no\.|n[º°]|#)\s*([A-Z0-9][A-Z0-9\-/]{2,})", re.I),
]
# Dominican tickets: "FACTURA VENTA   FTPAL-058285" has no "No." before the number.
TICKET_NUMBER_RE = re.compile(r"^FACTURA(?:\s+\w+)?\s+([A-Z]{2,6}-\d{4,})$", re.I)
CUSTOMER_ID_RE = re.compile(r"^(?:C[EÉ]DULA|RNC|PASAPORTE)\b\W*[\d-]{9,}", re.I)
# Description, tax of the row, amount of the row, and E when the row is exempt.
TAX_COLUMN_RE = re.compile(r"\b(?:ITBIS|IVA|TAX)\s+(?:VALOR|IMPORTE|AMOUNT)$", re.I)
TAXED_ITEM_RE = re.compile(
    r"^(?P<desc>[^\d\s].*?[A-Za-z].*?)\s+(?P<tax>\d[\d.,]*\.\d{2})\s+(?P<amt>\d[\d.,]*\.\d{2})(?:\s+[A-Z])?(?:\s+\W)?$"
)
ISSUE_RE = re.compile(r"\b(invoice date|issue date|date|issued|fecha|dated)\b", re.I)
DUE_RE = re.compile(r"\b(due date|due|vence|vencimiento)\b", re.I)
BILL_TO_RE = re.compile(r"\b(bill(?:ed)?\s*to|sold\s*to|customer|cliente)\b\s*:?", re.I)
KEYWORD_RE = re.compile(
    r"\b(invoice|receipt|factura|recibo|memorandum|from|bill(?:ed)?\s*to|date|no\.|tel\.?|rnc)\b", re.I
)
ITEM_RE = re.compile(
    r"^(?P<desc>[^\d$€£\s].*?[A-Za-z].*?)\s+(?P<qty>\d+(?:[.,]\d+)?)\s*(?:x\s*)?"
    r"(?P<unit>(?:RD\$|[$€£])?\s?\d[\d.,]*\d(?:\s?EUR)?)\s+"
    r"(?P<amt>-?(?:RD\$|[$€£])?\s?\d[\d.,]*\d(?:\s?EUR)?)$"
)


def _field(line: Line | None, value: str = "", confidence: str = "high") -> dict:
    if line is None or not value:
        return {"found": False, "line_ids": [], "value": "", "confidence": "high"}
    return {"found": True, "line_ids": [line.id], "value": value.strip(), "confidence": confidence}


def _segments(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"\s{2,}", text) if s.strip()]


def _label_line(line: Line) -> str | None:
    """Field name if ``line`` is a totals-block row such as "Sales Tax (8.25%)  $47.75".

    The label must sit in the row's first column, and the row may hold at most two
    numbers (rate + amount). That keeps item rows like "Shipping boxes (25)  12  $31.64
    $379.68" out of the totals.
    """
    segments = _segments(line.text)
    if not segments or len(NUMBER_TOKEN_RE.findall(line.text)) > 2:
        return None
    for name, rx in LABELS:
        if rx.search(segments[0]):
            return name
    return None


class RulesProvider(LLMProvider):
    name = "rules"
    supports_escalation = False

    def __init__(self, settings=None):
        self.settings = settings

    def model_for(self, tier: Tier) -> str:
        return "rules-v1"

    def complete_json(self, request: LLMRequest) -> LLMResponse:
        started = time.perf_counter()
        lines = request.document.lines if request.document else []
        order = self.settings.date_order if self.settings else "MDY"
        fields = {name: _field(None) for name in FIELD_NAMES}
        full = "\n".join(line.text for line in lines)

        if re.search(r"\b(invoice|factura)\b", full, re.I):
            doc_type = "invoice"
        elif re.search(r"\b(receipt|recibo|ticket)\b", full, re.I):
            doc_type = "receipt"
        else:
            doc_type = "other"

        # Labelled amounts. The grand total is the LAST "total" line that is not a subtotal.
        for line in lines:
            name = _label_line(line)
            amounts = list(MONEY_RE.finditer(line.text)) if name else []
            if not name or not amounts:
                continue
            if name == "total" or not fields[name]["found"]:
                fields[name] = _field(line, amounts[-1].group(0))
            if name == "tax_amount" and (rate := re.search(r"(\d+(?:[.,]\d+)?)\s*%", line.text)):
                fields["tax_rate"] = _field(line, rate.group(0))

        for line in lines:
            if m := TICKET_NUMBER_RE.search(" ".join(line.text.split())):
                fields["invoice_number"] = _field(line, m.group(1))
            if not fields["invoice_number"]["found"]:
                for rx in NUMBER_RES:
                    if m := rx.search(line.text):
                        fields["invoice_number"] = _field(line, m.group(1).rstrip(".:"))
                        break
            due = DUE_RE.search(line.text)
            issue = ISSUE_RE.search(line.text)
            if due and not fields["due_date"]["found"]:
                dates = [d for d in find_dates(line.text, order) if d[0] >= due.start()]
                if dates:
                    fields["due_date"] = _field(line, line.text[dates[0][0] : dates[0][1]])
            if issue and not fields["invoice_date"]["found"]:
                dates = [d for d in find_dates(line.text, order) if d[0] >= issue.start()]
                if due:
                    dates = [d for d in dates if d[0] < due.start()]
                if dates:
                    fields["invoice_date"] = _field(line, line.text[dates[0][0] : dates[0][1]])
            if (m := BILL_TO_RE.search(line.text)) and not fields["customer_name"]["found"]:
                # Same-row text after the label is often another column (dates, meta).
                rest = [x for x in _segments(line.text[m.end() :]) if not find_dates(x) and not KEYWORD_RE.search(x)]
                idx = lines.index(line)
                if rest:
                    fields["customer_name"] = _field(line, rest[0], "low")
                elif idx + 1 < len(lines) and (nxt := _segments(lines[idx + 1].text)):
                    fields["customer_name"] = _field(lines[idx + 1], nxt[0], "medium")

        # The customer of a ticket has no label: it is the line above the second identity number (the first is
        # the RNC of the seller).
        ids = [i for i, line in enumerate(lines) if CUSTOMER_ID_RE.search(line.text)]
        if not fields["customer_name"]["found"] and len(ids) == 2 and ids[1] > ids[0] + 1:
            above = lines[ids[1] - 1]
            fields["customer_name"] = _field(above, _segments(above.text)[0], "medium")

        for idx, line in enumerate(lines[:6]):
            candidates = [
                s for s in _segments(line.text) if not KEYWORD_RE.search(s) and len(re.findall(r"[A-Za-z]", s)) >= 3
            ]
            if candidates:
                fields["vendor_name"] = _field(line, candidates[0], "medium" if idx == 0 else "low")
                break

        currency_line = next((ln for ln in lines if ln.id in fields["total"]["line_ids"]), None)
        for line in ([currency_line] if currency_line else []) + lines:
            if found := find_currencies(line.text):
                s, e, _ = found[0]
                fields["currency"] = _field(line, line.text[s:e], "medium")
                break

        items = []
        tax_column = False
        for line in lines:
            tax_column = tax_column or bool(TAX_COLUMN_RE.search(line.text.strip()))
            if _label_line(line):
                continue
            if tax_column:
                if m := TAXED_ITEM_RE.match(line.text.strip()):
                    items.append(
                        {
                            "line_ids": [line.id],
                            "description": m.group("desc").strip(),
                            "quantity": "",
                            "unit_price": "",
                            "tax": m.group("tax"),
                            "amount": m.group("amt"),
                        }
                    )
                continue
            if m := ITEM_RE.match(line.text.strip()):
                items.append(
                    {
                        "line_ids": [line.id],
                        "description": m.group("desc").strip(),
                        "quantity": m.group("qty"),
                        "unit_price": m.group("unit").strip(),
                        "tax": "",
                        "amount": m.group("amt").strip(),
                    }
                )

        data = {"document_type": doc_type, "fields": fields, "line_items": items, "notes": ""}
        return LLMResponse(
            data=data,
            provider=self.name,
            model="rules-v1",
            tier=request.tier,
            latency_s=round(time.perf_counter() - started, 4),
        )
