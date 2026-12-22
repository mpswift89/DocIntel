"""Domain models shared by every stage. These are also the API response contract.

Coordinates: every BBox is in PDF points (1/72 inch) of the ORIGINAL page, origin at
the top-left. OCR boxes are mapped back through the inverse of the preprocessing
transform (rotation + deskew), so a reviewer UI can draw citations on the page the
user uploaded.

Money and numbers are carried as strings of exact Decimals ("1234.50") to avoid
float rounding in JSON.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from docintel.fields import FieldKind

PageRoute = Literal["digital", "scanned"]
LineSource = Literal["digital", "ocr"]


class BBox(BaseModel):
    x0: float
    y0: float
    x1: float
    y1: float

    @staticmethod
    def union(boxes: list[BBox]) -> BBox | None:
        if not boxes:
            return None
        return BBox(
            x0=min(b.x0 for b in boxes),
            y0=min(b.y0 for b in boxes),
            x1=max(b.x1 for b in boxes),
            y1=max(b.y1 for b in boxes),
        )

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def width(self) -> float:
        return self.x1 - self.x0


class Word(BaseModel):
    text: str
    bbox: BBox
    conf: float | None = None  # Tesseract 0-100; None for digital text


class Line(BaseModel):
    """One visual row of text. ``id`` is what the LLM cites, e.g. ``p1-l7``."""

    id: str
    page: int
    text: str
    bbox: BBox
    conf: float | None = None
    source: LineSource
    # Internal: the words and their [start, end) offsets inside ``text``. Used to
    # shrink a citation to the exact words that matched. Not serialized.
    words: list[Word] = Field(default_factory=list, exclude=True, repr=False)
    spans: list[tuple[int, int]] = Field(default_factory=list, exclude=True, repr=False)


class PageQuality(BaseModel):
    blur_score: float
    blurry: bool
    severely_blurry: bool
    rotation_deg: int = 0  # clockwise rotation applied to make the page upright
    orientation_confidence: float | None = None
    orientation_method: str | None = None
    skew_deg: float = 0.0  # deskew rotation applied (degrees, counter-clockwise positive)
    contrast_before: float
    contrast_after: float
    ocr_mean_conf: float | None = None
    ocr_word_count: int = 0
    steps: list[str] = Field(default_factory=list)


class PageInfo(BaseModel):
    number: int
    width_pt: float
    height_pt: float
    route: PageRoute
    route_reason: str
    text_layer_words: int
    image_coverage: float
    line_count: int = 0
    quality: PageQuality | None = None


class DocumentText(BaseModel):
    pages: list[PageInfo]
    lines: list[Line]

    def line_map(self) -> dict[str, Line]:
        return {line.id: line for line in self.lines}

    @property
    def kind(self) -> Literal["digital", "scanned", "mixed", "empty"]:
        routes = {p.route for p in self.pages}
        if not routes:
            return "empty"
        if len(routes) == 2:
            return "mixed"
        return routes.pop()


# ---------------------------------------------------------------------------------
# Extraction results
# ---------------------------------------------------------------------------------


class GroundingStatus(StrEnum):
    EXACT = "exact"  # value verified in the cited line(s)
    FUZZY = "fuzzy"  # approximate match in the cited line(s) (OCR noise)
    RELOCATED = "relocated"  # value found, but on lines other than those cited
    UNGROUNDED = "ungrounded"  # value not found anywhere: possible hallucination
    MISSING = "missing"  # model reported the field as not present


class Citation(BaseModel):
    line_ids: list[str]
    page: int | None = None
    text: str = ""  # the cited line text(s)
    bbox: BBox | None = None  # tight box around the matched words


class ExtractedField(BaseModel):
    name: str
    kind: FieldKind
    found: bool
    raw_value: str = ""  # as printed / as returned by the model
    value: str | None = None  # normalized: Decimal string, ISO date, ISO currency
    grounding: GroundingStatus = GroundingStatus.MISSING
    citation: Citation | None = None
    model_confidence: str = "high"
    confidence: float = 0.0
    issues: list[str] = Field(default_factory=list)


class LineItem(BaseModel):
    index: int
    description: str
    quantity: str | None = None
    unit_price: str | None = None
    tax: str | None = None  # tax of the row, when the document has such a column (ITBIS)
    amount: str | None = None
    raw: dict[str, str] = Field(default_factory=dict)
    grounding: GroundingStatus = GroundingStatus.MISSING
    citation: Citation | None = None
    confidence: float = 0.0
    issues: list[str] = Field(default_factory=list)


CheckStatus = Literal["pass", "fail", "skipped"]


class MathCheck(BaseModel):
    name: str
    status: CheckStatus
    message: str
    expected: str | None = None
    actual: str | None = None
    delta: str | None = None
    fields: list[str] = Field(default_factory=list)


class Reason(BaseModel):
    code: str
    message: str
    severity: Literal["hard", "soft"]
    field: str | None = None


DecisionStatus = Literal["auto_approved", "needs_review"]


class Decision(BaseModel):
    status: DecisionStatus
    confidence: float
    threshold: float
    reasons: list[Reason] = Field(default_factory=list)

    @property
    def hard_reasons(self) -> list[Reason]:
        return [r for r in self.reasons if r.severity == "hard"]


class Attempt(BaseModel):
    tier: str
    provider: str
    model: str
    latency_s: float
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    status: DecisionStatus | Literal["error"]
    confidence: float = 0.0
    reason_codes: list[str] = Field(default_factory=list)
    error: str | None = None


class ExtractionResult(BaseModel):
    document_id: str  # sha256 of the uploaded bytes
    filename: str
    pipeline_version: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    document_type: str = "unknown"
    document_kind: str = "empty"  # digital | scanned | mixed | empty
    fields: dict[str, ExtractedField]
    line_items: list[LineItem] = Field(default_factory=list)
    math_checks: list[MathCheck] = Field(default_factory=list)
    decision: Decision
    pages: list[PageInfo] = Field(default_factory=list)
    attempts: list[Attempt] = Field(default_factory=list)
    timings_s: dict[str, float] = Field(default_factory=dict)
    total_cost_usd: float = 0.0
    model_notes: str = ""

    def values(self) -> dict[str, str | None]:
        """Flat {field: normalized value} view, handy for exports and the eval."""
        return {name: (f.value if f.found else None) for name, f in self.fields.items()}
