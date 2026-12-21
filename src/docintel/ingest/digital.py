"""Digital route: read the PDF text layer with exact word boxes (no OCR)."""

from __future__ import annotations

import pymupdf

from docintel.ingest.layout import assemble_lines
from docintel.models import BBox, Line, Word


def digital_lines(page: pymupdf.Page, page_no: int) -> list[Line]:
    """Caller must hold ``PDF_LOCK``."""
    words = [Word(text=w[4], bbox=BBox(x0=w[0], y0=w[1], x1=w[2], y1=w[3]), conf=None) for w in page.get_text("words")]
    return assemble_lines(words, page_no, "digital")
