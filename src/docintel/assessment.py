"""From raw model output to a verified, scored, routed result. Pure and deterministic.

    LLMExtraction -> normalize -> ground -> verify math/dates -> confidence -> decision

No I/O and no model calls, so every rule here is unit-testable and every result is
reproducible from (document lines, model JSON, settings).
"""

from __future__ import annotations

from dataclasses import dataclass

from docintel.config import Settings
from docintel.extract.grounding import FUZZY_MIN_DESCRIPTION, Grounder, GroundingResult
from docintel.extract.normalize import (
    infer_decimal_separator,
    money_str,
    normalize_currency,
    number_str,
    parse_amount,
    parse_date,
    parse_percent,
)
from docintel.extract.schema import LLMExtraction, LLMField, LLMLineItem
from docintel.fields import FIELD_SPECS, FieldKind, FieldSpec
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
from docintel.routing.confidence import GROUNDING_SCORE, apply_math_evidence, decide, field_confidence, ocr_factor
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
    for key, conv in (("quantity", number_str), ("unit_price", money_str), ("amount", money_str)):
        raw = getattr(item, key)
        parsed[key] = conv(parse_amount(raw, hint)) if raw else None
        if raw and parsed[key] is None:
            issues.append(f'{key} "{raw}" is not a number')

    results: list[GroundingResult] = []
    if item.amount:
        results.append(grounder.ground(FieldKind.MONEY, item.amount, item.line_ids))
    if item.description:
        results.append(grounder.ground(FieldKind.TEXT, item.description, item.line_ids, minimum=FUZZY_MIN_DESCRIPTION))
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
        amount=parsed["amount"],
        raw={"quantity": item.quantity, "unit_price": item.unit_price, "amount": item.amount},
        grounding=status,
        citation=_merge_citations(results),
        confidence=round(confidence, 3),
        issues=issues,
    )


def assess(raw: LLMExtraction, doc: DocumentText, settings: Settings) -> Assessment:
    hint = infer_decimal_separator([line.text for line in doc.lines])
    grounder = Grounder(doc, settings, hint)
    fields = {spec.name: build_field(spec, raw.fields[spec.name], grounder, settings, hint) for spec in FIELD_SPECS}
    items = [build_item(i, it, grounder, hint) for i, it in enumerate(raw.line_items, start=1)]
    checks = verify_math(fields, items, settings.math_tolerance) + verify_dates(fields)
    apply_math_evidence(fields, items, checks)
    decision = decide(raw.document_type, fields, items, checks, doc, settings)
    return Assessment(raw.document_type, fields, items, checks, decision, raw.notes)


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
