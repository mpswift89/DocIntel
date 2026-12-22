"""Confidence scoring and the auto_approved / needs_review decision.

Field confidence is computed from evidence. The model's self-report is one small
factor that can only lower it:

    confidence = grounding x ocr_quality x model_self_report x parseable

    grounding    exact 1.0 | fuzzy 0.9 | relocated 0.8 | ungrounded 0.0
    ocr_quality  1.0 for digital text; for OCR, from the minimum Tesseract confidence
                 of the matched words (96 -> 1.0, 90 -> 0.93, 80 -> 0.80, 70 -> 0.68)
    self-report  high 1.0 | medium 0.9 | low 0.6
    parseable    1.0, or 0.3 when a money/date value cannot be parsed

Math is then used as independent evidence:
    passing check  -> each grounded field in it keeps only 25% of its doubt
                      (two independent readings agree, so a misread is unlikely)
    failing check  -> each field in it is capped at 0.4
Ungrounded values are never boosted: a total the model *computed* reconciles
perfectly, and that is exactly the error grounding exists to catch.

Document confidence is the weakest link (minimum over found fields, required fields
and line items). The decision is needs_review when any HARD reason fires or the
confidence is below DOCINTEL_AUTO_APPROVE_THRESHOLD; otherwise auto_approved.
"""

from __future__ import annotations

from docintel.config import Settings
from docintel.models import (
    Decision,
    DocumentText,
    ExtractedField,
    GroundingStatus,
    LineItem,
    MathCheck,
    Reason,
)

GROUNDING_SCORE = {
    GroundingStatus.EXACT: 1.0,
    GroundingStatus.FUZZY: 0.9,
    GroundingStatus.RELOCATED: 0.8,
    GroundingStatus.UNGROUNDED: 0.0,
    GroundingStatus.MISSING: 1.0,
}
MODEL_SCORE = {"high": 1.0, "medium": 0.9, "low": 0.6}
MATH_PASS_KEEP_DOUBT = 0.25
MATH_FAIL_CAP = 0.4
SEVERE_BLUR_CAP = 0.3
LOW_OCR_PAGE_CONF = 80.0

# Reasons a stronger model can plausibly fix by re-reading. Poor scans and empty
# documents are not on the list: a better model cannot read pixels that are not there.
ESCALATABLE = {
    "extraction_failed",
    "missing_required_field",
    "ungrounded_value",
    "unparseable_value",
    "math_mismatch",
    "date_inconsistency",
    "unsupported_document_type",
    "low_confidence_field",
}


def ocr_factor(conf: float | None) -> float:
    if conf is None:
        return 1.0
    return round(min(1.0, max(0.3, 0.55 + (conf - 60) * 0.0125)), 3)


def field_confidence(grounding: GroundingStatus, model_conf: str, ocr_conf: float | None, parse_ok: bool) -> float:
    score = GROUNDING_SCORE[grounding] * MODEL_SCORE.get(model_conf, 0.9) * ocr_factor(ocr_conf)
    return round(score * (1.0 if parse_ok else 0.3), 3)


def _grounded(status: GroundingStatus) -> bool:
    return status in (GroundingStatus.EXACT, GroundingStatus.FUZZY, GroundingStatus.RELOCATED)


def apply_math_evidence(fields: dict[str, ExtractedField], items: list[LineItem], checks: list[MathCheck]) -> None:
    by_index = {it.index: it for it in items}
    for check in checks:
        if check.status == "skipped":
            continue
        targets: list[ExtractedField | LineItem] = []
        for ref in check.fields:
            if ref in fields and fields[ref].found:
                targets.append(fields[ref])
            elif ref == "line_items":
                targets.extend(items)
            elif ref.startswith("line_items[") and (it := by_index.get(int(ref[11:-1]))):
                targets.append(it)
        for t in targets:
            if check.status == "pass" and _grounded(t.grounding):
                t.confidence = round(1 - (1 - t.confidence) * MATH_PASS_KEEP_DOUBT, 3)
            elif check.status == "fail":
                t.confidence = min(t.confidence, MATH_FAIL_CAP)
                if check.message not in t.issues:
                    t.issues.append(check.message)


def decide(
    document_type: str,
    fields: dict[str, ExtractedField],
    items: list[LineItem],
    checks: list[MathCheck],
    doc: DocumentText,
    settings: Settings,
) -> Decision:
    reasons: list[Reason] = []

    def hard(code: str, message: str, field: str | None = None) -> None:
        reasons.append(Reason(code=code, message=message, severity="hard", field=field))

    def soft(code: str, message: str, field: str | None = None) -> None:
        reasons.append(Reason(code=code, message=message, severity="soft", field=field))

    if document_type == "other":
        hard("unsupported_document_type", "the document does not look like an invoice or receipt")

    scores: list[float] = []
    for name in settings.required_fields:
        f = fields.get(name)
        if f is None or not f.found:
            hard("missing_required_field", f"required field '{name}' was not found", name)
            scores.append(0.0)

    for name, f in fields.items():
        if not f.found:
            continue
        scores.append(f.confidence)
        if f.grounding is GroundingStatus.UNGROUNDED:
            hard("ungrounded_value", f"{name}: {f.issues[-1] if f.issues else 'not found in document'}", name)
        if f.value is None:
            hard("unparseable_value", f'{name}: could not parse "{f.raw_value}" as {f.kind}', name)
        if f.grounding is GroundingStatus.RELOCATED:
            soft("citation_corrected", f"{name}: {f.issues[0] if f.issues else 'citation corrected'}", name)

    for it in items:
        scores.append(it.confidence)
        if it.grounding is GroundingStatus.UNGROUNDED:
            hard("ungrounded_value", f"line item {it.index} ({it.description[:40]}) not found in document",
                 f"line_items[{it.index}]")  # fmt: skip

    for check in checks:
        if check.status == "fail":
            code = "date_inconsistency" if check.name.startswith("due_date") else "math_mismatch"
            hard(code, check.message, check.name)

    for page in doc.pages:
        q = page.quality
        if q is None:
            continue
        if q.severely_blurry:
            hard("poor_scan_quality", f"page {page.number} is severely blurred (score {q.blur_score})")
            scores.append(SEVERE_BLUR_CAP)
        elif q.blurry:
            soft("blurry_page", f"page {page.number} is blurry (score {q.blur_score}); sharpened before OCR")
        if q.ocr_mean_conf is not None and q.ocr_mean_conf < LOW_OCR_PAGE_CONF:
            soft("low_ocr_confidence", f"page {page.number} mean OCR confidence {q.ocr_mean_conf:.0f}%")

    confidence = round(min(scores), 3) if scores else 0.0
    threshold = settings.auto_approve_threshold
    for name, f in fields.items():
        if f.found and f.confidence < threshold and f.grounding is not GroundingStatus.UNGROUNDED:
            soft("low_confidence_field", f"{name}: confidence {f.confidence:.2f} < {threshold}", name)

    blocked = any(r.severity == "hard" for r in reasons) or confidence < threshold
    return Decision(
        status="needs_review" if blocked else "auto_approved",
        confidence=confidence,
        threshold=threshold,
        reasons=reasons,
    )


def should_escalate(decision: Decision, fields: dict[str, ExtractedField] | None = None) -> bool:
    """True when a stronger model may fix what is wrong.

    A field can be doubtful because the model was unsure, or because the OCR was. In the second case (value found
    exactly where the model said, model sure) the stronger model would read the same text again, for nothing.
    """

    def helps(reason: Reason) -> bool:
        if reason.code == "low_confidence_field" and fields and (f := fields.get(reason.field or "")):
            return f.model_confidence != "high" or f.grounding is not GroundingStatus.EXACT
        return reason.code in ESCALATABLE

    return decision.status == "needs_review" and any(helps(r) for r in decision.reasons)
