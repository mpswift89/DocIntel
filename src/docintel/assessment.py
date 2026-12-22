"""From raw model output to a verified, scored, routed result. Pure and deterministic.

    LLMExtraction -> normalize -> ground -> verify math/dates -> confidence -> decision

No I/O and no model calls, so every rule here is unit-testable and every result is
reproducible from (document lines, model JSON, settings).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from docintel.config import Settings
from docintel.extract.grounding import FUZZY_MIN_DESCRIPTION, Grounder, GroundingResult
from docintel.extract.normalize import (
    find_numbers,
    infer_decimal_separator,
    money_str,
    normalize_currency,
    number_str,
    parse_amount,
    parse_date,
    parse_percent,
)
from docintel.extract.schema import LLMExtraction, LLMField, LLMLineItem
from docintel.fields import FIELD_SPECS, MONEY_FIELDS, FieldKind, FieldSpec
from docintel.models import (
    BBox,
    Citation,
    Decision,
    DocumentText,
    ExtractedField,
    GroundingStatus,
    LineItem,
    MathCheck,
)
from docintel.routing.confidence import (
    ESCALATABLE,
    GROUNDING_SCORE,
    apply_math_evidence,
    decide,
    field_confidence,
    ocr_factor,
    should_escalate,
)
from docintel.verify import verify_dates, verify_math

_RANK = {
    GroundingStatus.UNGROUNDED: 0,
    GroundingStatus.RELOCATED: 1,
    GroundingStatus.FUZZY: 2,
    GroundingStatus.EXACT: 3,
    GroundingStatus.MISSING: 4,
}


@dataclass
class Assessment:
    document_type: str
    fields: dict[str, ExtractedField]
    line_items: list[LineItem]
    math_checks: list[MathCheck]
    decision: Decision
    notes: str = ""
    raw: LLMExtraction | None = None  # what the model answered


def normalize_value(spec: FieldSpec, raw: str, settings: Settings, hint: str) -> str | None:
    if spec.kind is FieldKind.MONEY:
        v = parse_amount(raw, hint)
        if v is not None and spec.name == "discount":
            v = abs(v)
        return money_str(v)
    if spec.kind is FieldKind.PERCENT:
        return number_str(parse_percent(raw, hint))
    if spec.kind is FieldKind.DATE:
        d = parse_date(raw, settings.date_order)
        return d.isoformat() if d else None
    if spec.kind is FieldKind.CURRENCY:
        return normalize_currency(raw, settings.dollar_currency)
    return " ".join(raw.split()) or None


def build_field(spec: FieldSpec, llm: LLMField, grounder: Grounder, settings: Settings, hint: str) -> ExtractedField:
    if not llm.found:
        return ExtractedField(
            name=spec.name,
            kind=spec.kind,
            found=False,
            grounding=GroundingStatus.MISSING,
            model_confidence=llm.confidence,
            confidence=1.0,
        )
    value = normalize_value(spec, llm.value, settings, hint)
    g = grounder.ground(spec.kind, llm.value, llm.line_ids)
    issues = list(g.issues)
    if value is None:
        issues.append(f"could not parse as {spec.kind}")
    return ExtractedField(
        name=spec.name,
        kind=spec.kind,
        found=True,
        raw_value=llm.value,
        value=value,
        grounding=g.status,
        citation=g.citation,
        model_confidence=llm.confidence,
        confidence=field_confidence(g.status, llm.confidence, g.matched_conf, value is not None),
        issues=issues,
    )


def _merge_citations(results: list[GroundingResult]) -> Citation | None:
    cits = [r.citation for r in results if r.citation]
    if not cits:
        return None
    ids = list(dict.fromkeys(i for c in cits for i in c.line_ids))
    texts = list(dict.fromkeys(c.text for c in cits))
    return Citation(
        line_ids=ids,
        page=cits[0].page,
        text=" | ".join(texts),
        bbox=BBox.union([c.bbox for c in cits if c.bbox]),
    )


def build_item(index: int, item: LLMLineItem, grounder: Grounder, hint: str) -> LineItem:
    issues: list[str] = []
    parsed: dict[str, str | None] = {}
    for key, conv in (("quantity", number_str), ("unit_price", money_str), ("tax", money_str), ("amount", money_str)):
        raw = getattr(item, key)
        parsed[key] = conv(parse_amount(raw, hint)) if raw else None
        if raw and parsed[key] is None:
            issues.append(f'{key} "{raw}" is not a number')

    results: list[GroundingResult] = []
    if item.amount:
        results.append(grounder.ground(FieldKind.MONEY, item.amount, item.line_ids))
    if item.description:
        found = grounder.ground(FieldKind.TEXT, item.description, item.line_ids, minimum=FUZZY_MIN_DESCRIPTION)
        if found.status is GroundingStatus.UNGROUNDED:
            wrapped = grounder.ground_wrapped(item.description, item.line_ids, minimum=FUZZY_MIN_DESCRIPTION)
            found = wrapped or found
        results.append(found)
    status = min((r.status for r in results), key=_RANK.__getitem__, default=GroundingStatus.UNGROUNDED)
    for r in results:
        issues.extend(r.issues)
    confs = [r.matched_conf for r in results if r.matched_conf is not None]
    confidence = GROUNDING_SCORE[status] * ocr_factor(min(confs) if confs else None)
    if any("is not a number" in i for i in issues):
        confidence *= 0.3
    return LineItem(
        index=index,
        description=" ".join(item.description.split()),
        quantity=parsed["quantity"],
        unit_price=parsed["unit_price"],
        tax=None if "%" in item.tax else parsed["tax"],  # a rate column is not an amount
        amount=parsed["amount"],
        raw={"quantity": item.quantity, "unit_price": item.unit_price, "tax": item.tax, "amount": item.amount},
        grounding=status,
        citation=_merge_citations(results),
        confidence=round(confidence, 3),
        issues=issues,
    )


def drop_headings(items: list[LineItem], fields: dict[str, ExtractedField], tolerance: Decimal) -> list[LineItem]:
    """Remove rows without an amount of their own when the other rows already explain the whole subtotal.

    A courier ticket prints the package ("ANMIA001185448 - LBS 9.40") above its charges, and models list it as an
    item, without an amount or with the amount of the row below. If the remaining rows do not add up, everything
    stays: the row may be an item whose amount was missed.
    """
    billed = [it for it in items if it.amount is not None and it.grounding is not GroundingStatus.RELOCATED]
    if not billed or len(billed) == len(items):
        return items
    sums = [c for c in verify_math(fields, billed, tolerance) if c.name.startswith("items_sum_to")]
    if not sums or any(c.status != "pass" for c in sums):
        return items
    return [it.model_copy(update={"index": n}) for n, it in enumerate(billed, start=1)]


def fix_swapped_columns(items: list[LineItem], fields: dict[str, ExtractedField], tolerance: Decimal) -> list[LineItem]:
    """Exchange tax and amount when the sums prove that the model named the two columns the wrong way round."""
    subtotal, tax = fields["subtotal"].value, fields["tax_amount"].value
    if not (items and subtotal and tax) or subtotal == tax or any(it.amount is None or it.tax is None for it in items):
        return items
    amounts, taxes = (sum(Decimal(getattr(it, k) or 0) for it in items) for k in ("amount", "tax"))
    if abs(amounts - Decimal(tax)) > tolerance or abs(taxes - Decimal(subtotal)) > tolerance:
        return items
    return [it.model_copy(update={"amount": it.tax, "tax": it.amount}) for it in items]


_AMOUNT_RE = re.compile(r"\d[.,]\s?\d{2}(?!\d)")
_NOT_MONEY_RE = re.compile(r"%|\b(?:lbs?|kgs?|libras?|peso)\b", re.I)


def nothing_left_to_read(a: Assessment, doc: DocumentText) -> bool:
    """True when the sums fail although every printed amount was copied exactly and used.

    Then the mistake is on the paper (or in the scan) and a second reading would return the same numbers.
    """
    problems = {r.code for r in a.decision.reasons if r.severity == "hard"}
    if problems != {"math_mismatch"} or not a.line_items:
        return False
    money = [a.fields[n] for n in MONEY_FIELDS if a.fields[n].found]
    if any(f.grounding is not GroundingStatus.EXACT or f.model_confidence != "high" for f in money):
        return False
    if any(it.grounding in (GroundingStatus.UNGROUNDED, GroundingStatus.RELOCATED) for it in a.line_items):
        return False
    cited = {i for x in (*money, *a.line_items) if x.citation for i in x.citation.line_ids}
    at = [n for n, line in enumerate(doc.lines) if line.id in cited]
    used = {Decimal(f.value) for f in money if f.value}
    used |= {Decimal(v) for it in a.line_items for v in (it.quantity, it.unit_price, it.tax, it.amount) if v}
    hint = infer_decimal_separator([line.text for line in doc.lines])
    printed = {
        abs(v)
        for line in doc.lines[min(at) : max(at) + 1]
        for s, e, v in find_numbers(line.text, hint)
        if re.search(r"\d[.,]\d{2}$", line.text[s:e]) and not _NOT_MONEY_RE.search(line.text[max(0, s - 6) : e + 4])
    }
    return printed <= used | {Decimal(0)}


def worth_a_second_look(raw: LLMExtraction, doc: DocumentText, settings: Settings) -> bool:
    """Could a stronger reading of the same text get this document approved?

    The best case is computed, not guessed: the same answer, scored as if the model had been sure of every value.
    If that is still not enough for a reason that no reading can change (a weak scan, sums that fail on the paper),
    a person decides now, instead of after another minute of thinking.
    """
    sure = {name: f.model_copy(update={"confidence": "high"}) for name, f in raw.fields.items()}
    best = assess(raw.model_copy(update={"fields": sure}), doc, settings)
    if best.decision.status == "auto_approved":
        return True
    if any(r.code not in ESCALATABLE for r in best.decision.hard_reasons):
        return False  # a severely blurred page goes to a person, whatever is read on it
    if best.document_type == "other" and not any(_AMOUNT_RE.search(line.text) for line in doc.lines):
        return False  # a letter: there is no amount anywhere to be found
    return should_escalate(best.decision, best.fields) and not nothing_left_to_read(best, doc)


_NUMBER_LABEL_RE = re.compile(
    r"\b(?:invoice|inv|bill|receipt|rcpt|ticket|number|num|nr|document|doc|ref|reference"
    r"|factura|fact|fac|recibo|rec|tique|n[uú]mero|comprobante|documento|referencia)\b|#|\bno\.|\bn[º°]",
    re.I,
)
UNLABELLED_CAP = 0.6


def check_number_label(field: ExtractedField, doc: DocumentText) -> None:
    """An invoice number needs a label (FACTURA, Invoice #...) on its line or just above it.

    When a document has no number, models offer the next code they see, such as the customer's. It is printed and
    well read, so nothing else catches it. A person confirms a number without a label.
    """
    if not field.found or not field.citation or not field.citation.line_ids:
        return
    at = next((n for n, line in enumerate(doc.lines) if line.id == field.citation.line_ids[0]), 0)
    if any(_NUMBER_LABEL_RE.search(line.text) for line in doc.lines[max(0, at - 2) : at + 1]):
        return
    field.confidence = min(field.confidence, UNLABELLED_CAP)
    field.issues.append("printed without a label such as FACTURA or Invoice: it may be another code")


_CUSTOMER_LABEL_RE = re.compile(r"\b(?:bill|sold|ship|to|customer|client|cliente|para|se[nñ]or(?:es|a)?)\b", re.I)


def check_customer_place(fields: dict[str, ExtractedField], doc: DocumentText) -> None:
    """A name without a label right under the vendor is more likely its branch or city than the customer."""
    vendor, customer = fields["vendor_name"], fields["customer_name"]
    if not (vendor.citation and customer.citation):
        return
    order = {line.id: n for n, line in enumerate(doc.lines)}
    v, c = order[vendor.citation.line_ids[-1]], order[customer.citation.line_ids[0]]
    if c != v + 1 or _CUSTOMER_LABEL_RE.search(doc.lines[c].text):
        return
    customer.confidence = min(customer.confidence, UNLABELLED_CAP)
    customer.issues.append("printed right under the vendor, without a label: it may be its branch or city")


def assess(raw: LLMExtraction, doc: DocumentText, settings: Settings) -> Assessment:
    hint = infer_decimal_separator([line.text for line in doc.lines])
    grounder = Grounder(doc, settings, hint)
    fields = {spec.name: build_field(spec, raw.fields[spec.name], grounder, settings, hint) for spec in FIELD_SPECS}
    items = [build_item(i, it, grounder, hint) for i, it in enumerate(raw.line_items, start=1)]
    items = fix_swapped_columns(items, fields, settings.math_tolerance)
    items = drop_headings(items, fields, settings.math_tolerance)
    checks = verify_math(fields, items, settings.math_tolerance) + verify_dates(fields)
    apply_math_evidence(fields, items, checks)
    check_number_label(fields["invoice_number"], doc)
    check_customer_place(fields, doc)
    decision = decide(raw.document_type, fields, items, checks, doc, settings)
    return Assessment(raw.document_type, fields, items, checks, decision, raw.notes, raw)


def feedback_for(assessment: Assessment) -> list[str]:
    """Plain-language problems to hand the escalation tier (never the expected answers)."""
    notes: list[str] = []
    for r in assessment.decision.reasons:
        if r.code == "missing_required_field":
            notes.append(f"{r.field} was not extracted. Check whether it is printed, possibly under another label.")
        elif r.code == "ungrounded_value":
            notes.append(f"{r.message}. Copy values only from the document text.")
        elif r.code == "unparseable_value":
            notes.append(f"{r.message}.")
        elif r.code == "math_mismatch":
            notes.append(f"The extracted numbers do not add up ({r.message}). Re-read each amount.")
        elif r.code == "date_inconsistency":
            notes.append(f"{r.message}. Re-read both dates.")
        elif r.code == "unsupported_document_type":
            notes.append("document_type was 'other'. Confirm whether this is an invoice or a receipt.")
        elif r.code == "low_confidence_field":
            notes.append(f"{r.message}. Double-check this value and its line ids.")
    return list(dict.fromkeys(notes))
