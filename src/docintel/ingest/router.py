"""Digital vs. scanned routing, decided per page.

A page is *digital* when it carries a usable text layer: enough words, and few
unmappable glyphs (fonts without a ToUnicode map come out as U+FFFD or private-use
characters). Everything else is *scanned* and goes to OpenCV + Tesseract: image-only
pages, garbled text layers, and pages whose text was converted to vector outlines.

Deciding per page matters: a digital invoice with a scanned receipt appended is
common, and each page then takes the right path.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

import pymupdf

from docintel.config import Settings
from docintel.models import PageRoute


@dataclass(frozen=True)
class RouteDecision:
    route: PageRoute
    reason: str
    text_layer_words: int
    image_coverage: float
    garbage_ratio: float


def _garbage_ratio(text: str) -> float:
    if not text:
        return 0.0
    bad = sum(1 for ch in text if ch == "\ufffd" or unicodedata.category(ch) in {"Co", "Cs", "Cc"})
    return bad / len(text)


def _image_coverage(page: pymupdf.Page) -> float:
    area = abs(page.rect)
    if area <= 0:
        return 0.0
    covered = 0.0
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"]) & page.rect
        if not r.is_empty:
            covered += abs(r)
    return min(covered / area, 1.0)


def route_page(page: pymupdf.Page, settings: Settings) -> RouteDecision:
    """Caller must hold ``PDF_LOCK``."""
    words = page.get_text("words")
    text = "".join(w[4] for w in words)
    n = len(words)
    garbage = _garbage_ratio(text)
    coverage = _image_coverage(page)

    def decide(route: PageRoute, reason: str) -> RouteDecision:
        return RouteDecision(route, reason, n, round(coverage, 3), round(garbage, 3))

    if settings.force_ocr:
        return decide("scanned", "OCR forced by DOCINTEL_FORCE_OCR")
    if n >= settings.digital_min_words and garbage < 0.05:
        extra = " over a full-page image (OCR'd scan)" if coverage > 0.9 else ""
        return decide("digital", f"text layer with {n} words{extra}")
    if n >= settings.digital_min_words:
        return decide("scanned", f"text layer is garbled ({garbage:.0%} unmappable glyphs)")
    if coverage >= 0.25:
        return decide("scanned", f"image covers {coverage:.0%} of the page; text layer has {n} words")
    if n > 0:
        return decide("digital", f"sparse text layer ({n} words) and no significant images")
    return decide("scanned", "no text layer (blank or text drawn as vector outlines)")
