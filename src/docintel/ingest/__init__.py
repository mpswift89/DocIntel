"""Ingestion: bytes -> routed pages -> numbered text lines with boxes and confidences."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pymupdf

from docintel.config import Settings
from docintel.ingest.digital import digital_lines
from docintel.ingest.loader import PDF_LOCK, LoadedDocument, load_document
from docintel.ingest.ocr import ensure_tesseract, ocr_page
from docintel.ingest.router import route_page
from docintel.models import DocumentText, Line, PageInfo

__all__ = ["load_document", "read_document", "render_page"]


def render_page(page: pymupdf.Page, dpi: float) -> np.ndarray:
    """Rasterize to an 8-bit grayscale array. Caller must hold ``PDF_LOCK``."""
    pix = page.get_pixmap(matrix=pymupdf.Matrix(dpi / 72, dpi / 72), colorspace=pymupdf.csGRAY, alpha=False)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()


def read_document(loaded: LoadedDocument, settings: Settings) -> DocumentText:
    pages: list[PageInfo] = []
    lines_by_page: dict[int, list[Line]] = {}
    to_ocr: list[tuple[int, np.ndarray, float, bool]] = []  # page number, image, pixels per point, is a photo

    with PDF_LOCK:
        for index in range(loaded.page_count):
            page = loaded.pdf[index]
            number = index + 1
            decision = route_page(page, settings)
            pages.append(
                PageInfo(
                    number=number,
                    width_pt=round(page.rect.width, 2),
                    height_pt=round(page.rect.height, 2),
                    route=decision.route,
                    route_reason=decision.reason,
                    text_layer_words=decision.text_layer_words,
                    image_coverage=decision.image_coverage,
                )
            )
            if decision.route == "digital":
                lines_by_page[number] = digital_lines(page, number)
            else:
                # An image file is one point per pixel, so 300 dpi would enlarge a phone photo four times: slow, and
                # worse to read. Its page is rendered at the size of a normal scan instead.
                photo = loaded.source_type != "pdf"
                dpi: float = settings.ocr_dpi
                megapixels = abs(page.rect) * (dpi / 72) ** 2 / 1e6
                if photo and megapixels > settings.ocr_max_megapixels:
                    dpi *= (settings.ocr_max_megapixels / megapixels) ** 0.5
                to_ocr.append((number, render_page(page, dpi), dpi / 72.0, photo))

    if to_ocr:
        ensure_tesseract(settings)
        workers = max(1, min(settings.ocr_workers, len(to_ocr)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ocr") as pool:
            results = list(pool.map(lambda job: ocr_page(job[1], job[0], job[2], settings, photo=job[3]), to_ocr))
        for (number, *_), (page_lines, quality) in zip(to_ocr, results, strict=True):
            lines_by_page[number] = page_lines
            pages[number - 1].quality = quality

    lines: list[Line] = []
    for info in pages:
        page_lines = lines_by_page.get(info.number, [])
        info.line_count = len(page_lines)
        lines.extend(page_lines)
    return DocumentText(pages=pages, lines=lines)
