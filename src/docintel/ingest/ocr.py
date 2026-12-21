"""Tesseract OCR: orientation detection and word extraction with confidences."""

from __future__ import annotations

import os
import re

import cv2
import numpy as np
import pytesseract
from pytesseract import Output, TesseractError, TesseractNotFoundError

from docintel.config import Settings
from docintel.errors import OCRUnavailableError
from docintel.ingest.layout import assemble_lines, group_rows, split_columns
from docintel.ingest.preprocess import Preprocessed, preprocess, rotate90
from docintel.models import BBox, Line, PageQuality, Word

# Pages are OCR'd in parallel threads; stop each Tesseract process from also
# spawning one OpenMP thread per core.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")

# OSD orientation confidence below which we fall back to the OCR vote.
OSD_MIN_CONF = 2.0
# Column segments below this mean word confidence get a single-line re-read.
REREAD_BELOW_CONF = 85.0

_INSTALL_HINT = (
    "macOS: brew install tesseract | Debian/Ubuntu: apt-get install tesseract-ocr | "
    "or point DOCINTEL_TESSERACT_CMD at the binary."
)


def ensure_tesseract(settings: Settings) -> str:
    if settings.tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd
    try:
        return str(pytesseract.get_tesseract_version())
    except (TesseractNotFoundError, OSError) as exc:
        raise OCRUnavailableError("Tesseract is not installed or not on PATH.", hint=_INSTALL_HINT) from exc


def _ocr_vote(gray: np.ndarray, settings: Settings) -> tuple[int, float, str]:
    """Fallback orientation: OCR the page at each 90 degree step and keep the most legible."""
    scale = min(1.0, 1600 / max(gray.shape))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    scores: dict[int, float] = {}
    for deg in (0, 90, 180, 270):
        img, _ = rotate90(small, deg)
        d = pytesseract.image_to_data(img, lang=settings.tesseract_lang, config="--psm 6", output_type=Output.DICT)
        scores[deg] = sum(
            float(c)
            for t, c in zip(d["text"], d["conf"], strict=True)
            if float(c) > 0 and len(re.sub(r"\W", "", t or "")) >= 3
        )
    best = max(scores, key=lambda k: scores[k])
    total = sum(scores.values()) or 1.0
    return best, round(scores[best] / total, 3), "ocr_vote"


def detect_orientation(gray: np.ndarray, settings: Settings) -> tuple[int, float | None, str]:
    """Clockwise rotation (0/90/180/270) that makes the page upright."""
    try:
        osd = pytesseract.image_to_osd(gray, config="--psm 0 -c min_characters_to_try=10", output_type=Output.DICT)
        conf = float(osd.get("orientation_conf", 0.0))
        if conf >= OSD_MIN_CONF:
            # OSD "rotate" is the clockwise rotation that corrects the page.
            return int(osd.get("rotate", 0)) % 360, round(conf, 2), "osd"
    except TesseractError:
        pass  # too little text for OSD: use the vote
    return _ocr_vote(gray, settings)


def ocr_words(gray: np.ndarray, settings: Settings) -> list[tuple[str, tuple[int, int, int, int], float]]:
    config = f"--oem 1 --psm {settings.tesseract_psm} -c preserve_interword_spaces=1"
    d = pytesseract.image_to_data(gray, lang=settings.tesseract_lang, config=config, output_type=Output.DICT)
    out: list[tuple[str, tuple[int, int, int, int], float]] = []
    for i, raw in enumerate(d["text"]):
        text = (raw or "").strip()
        conf = float(d["conf"][i])
        if not text or conf < 0:
            continue
        has_alnum = any(c.isalnum() for c in text)
        if conf < 5 or (not has_alnum and conf < 50):  # specks read as punctuation
            continue
        x, y, w, h = d["left"][i], d["top"][i], d["width"][i], d["height"][i]
        out.append((text, (x, y, x + w, y + h), conf))
    return out


def reread_low_confidence(image: np.ndarray, words: list[Word], settings: Settings) -> tuple[list[Word], int]:
    """Second pass: re-OCR low-confidence column segments one line at a time.

    Page-level segmentation struggles with mixed font sizes: a 26 pt bold title came
    out as "| n VO i ce" (76%) next to 9 pt body text. The same crop read alone with
    ``--psm 7`` (single line) returns "Invoice" (95%). Large text (> 60 px) is also tried
    at half scale, closer to Tesseract's preferred x-height. A segment is replaced
    only when the re-read is at least 5 points more confident.
    Returns (words, number of segments replaced).
    """
    replaced = 0
    out: list[Word] = []
    h_img, w_img = image.shape[:2]
    for row in group_rows(words):
        for seg in split_columns(row):
            confs = [w.conf for w in seg if w.conf is not None]
            mean = sum(confs) / len(confs) if confs else 100.0
            if mean >= REREAD_BELOW_CONF:
                out.extend(seg)
                continue
            box = BBox.union([w.bbox for w in seg])
            pad = int(max(6, 0.25 * box.height))
            x0, y0 = max(0, int(box.x0) - pad), max(0, int(box.y0) - pad)
            x1, y1 = min(w_img, int(box.x1) + pad), min(h_img, int(box.y1) + pad)
            crop = image[y0:y1, x0:x1]
            best: tuple[float, list[Word]] | None = None
            for scale in (1.0, 0.5) if box.height > 60 else (1.0,):
                img = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale != 1 else crop
                d = pytesseract.image_to_data(
                    img, lang=settings.tesseract_lang, config="--oem 1 --psm 7", output_type=Output.DICT
                )
                cand = [
                    Word(
                        text=t.strip(),
                        bbox=BBox(
                            x0=x0 + d["left"][i] / scale,
                            y0=y0 + d["top"][i] / scale,
                            x1=x0 + (d["left"][i] + d["width"][i]) / scale,
                            y1=y0 + (d["top"][i] + d["height"][i]) / scale,
                        ),
                        conf=float(d["conf"][i]),
                    )
                    for i, t in enumerate(d["text"])
                    if (t or "").strip() and float(d["conf"][i]) >= 0
                ]
                if cand:
                    score = sum(w.conf or 0 for w in cand) / len(cand)
                    if best is None or score > best[0]:
                        best = (score, cand)
            if best and best[0] >= mean + 5:
                out.extend(best[1])
                replaced += 1
            else:
                out.extend(seg)
    return out, replaced


def _to_points(pre: Preprocessed, box: BBox, scale: float) -> BBox:
    x0, y0, x1, y1 = pre.to_original(box.x0, box.y0, box.x1, box.y1)
    return BBox(x0=x0 / scale, y0=y0 / scale, x1=x1 / scale, y1=y1 / scale)


def ocr_page(image: np.ndarray, page_no: int, scale: float, settings: Settings) -> tuple[list[Line], PageQuality]:
    """Preprocess and OCR one rendered page.

    ``scale`` is pixels per PDF point (dpi / 72). Lines are assembled in the
    deskewed image (where text rows are horizontal) and then every box is mapped
    back to original-page points.
    """
    pre = preprocess(image, settings, orientation_fn=lambda g: detect_orientation(g, settings))
    raw = ocr_words(pre.image, settings)
    words = [Word(text=t, bbox=BBox(x0=b[0], y0=b[1], x1=b[2], y1=b[3]), conf=c) for t, b, c in raw]
    words, reread = reread_low_confidence(pre.image, words, settings)
    if reread:
        pre.quality.steps.append(f"reread_{reread}_low_conf_segments")
    lines = assemble_lines(words, page_no, "ocr")
    for line in lines:
        for w in line.words:
            w.bbox = _to_points(pre, w.bbox, scale)
        line.bbox = BBox.union([w.bbox for w in line.words]) or line.bbox
    confs = [c for _, _, c in raw]
    pre.quality.ocr_word_count = len(raw)
    pre.quality.ocr_mean_conf = round(sum(confs) / len(confs), 1) if confs else None
    return lines, pre.quality
