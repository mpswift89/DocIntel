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
OSD_MIN_CONF_TURN = 6.0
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
        turned = int(osd.get("rotate", 0)) % 360 != 0
        # Turning a page that was right destroys it, so that needs more proof than leaving it as it is.
        if conf >= (OSD_MIN_CONF_TURN if turned else OSD_MIN_CONF):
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
    # Ghosts: a second copy of a word squeezed into a few pixels ("Desi" in a 7 x 6 px box), with a high confidence.
    usual = float(np.median([b[3] - b[1] for _, b, _ in out])) if out else 0.0
    return [(t, b, c) for t, b, c in out if b[3] - b[1] >= 0.35 * usual or sum(ch.isalnum() for ch in t) < 2]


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


_PESO_RE = re.compile(r"^R[DO0](?:S\$|\$|S)(?=[\dSOoIl.,]+$)")
_HEAD_RE = re.compile(r"^(?:RD\$|US\$|[$€£])?\d{1,3}(?:,\d{3})*,?$")


def repair_amounts(words: list[Word]) -> list[Word]:
    """Undo two mistakes Tesseract makes in amounts, before the text is split into lines.

    1. Look-alike letters after the peso sign: "RDSO.00" -> "RD$0.00", "RD$S05.04" -> "RD$505.04".
    2. A space inside a number: "RD$2, 764.36" or "RD$2 ,764.36" -> "RD$2,764.36", "184 .35" -> "184.35".
    Only the characters are repaired. If the repair is wrong the totals stop adding up and a person looks at it.
    """
    out: list[Word] = []
    for row in group_rows(words):
        joined: list[Word] = []
        for w in row:
            text = w.text.strip()
            if m := _PESO_RE.match(text):
                number = text[m.end() :].translate(str.maketrans("SOoIl", "50011"))
                if re.fullmatch(r"[\d.,]*", number):
                    text = f"RD${number}"
            prev = joined[-1] if joined else None
            near = prev is not None and w.bbox.x0 - prev.bbox.x1 < 1.1 * max(w.bbox.height, prev.bbox.height)
            glue = near and (
                (re.fullmatch(r"[.,](?:\d{2})?", text) and re.search(r"\d$", prev.text))
                or (re.fullmatch(r"(?:,\d{3})+(?:\.\d{2})?", text) and re.search(r"(?:^|\$|,)\d{1,3}$", prev.text))
                or (re.fullmatch(r"\d{2}", text) and re.search(r"\d[.,]$", prev.text))
                or (re.fullmatch(r"\d{3}(?:,\d{3})*\.\d{2}", text) and _HEAD_RE.match(prev.text)
                    and (prev.text.endswith(",") or "$" in prev.text))
                or (re.fullmatch(r"\d{2}", text) and re.fullmatch(r"RD\$\d{1,3}(?:,\d{3})*", prev.text))
                or (prev.text in ("RD$", "$", "US$") and re.match(r"\d", text))
            )  # fmt: skip
            if glue and prev is not None:
                sep = ""
                if prev.text[-1].isdigit() and text[0].isdigit():
                    sep = "." if len(text) == 2 else ","
                joined[-1] = Word(
                    text=prev.text + sep + text,
                    bbox=BBox.union([prev.bbox, w.bbox]) or prev.bbox,
                    conf=min(prev.conf or 0, w.conf or 0),
                )
            else:
                joined.append(w.model_copy(update={"text": text}))
        out.extend(joined)
    return out


_TOTAL_LABEL_RE = re.compile(r"^\W*(?:sub-?)?total\b|^(?:itbis|iva|vat|tax|descuento|discount)\W*$", re.I)
_WHOLE_AMOUNT_RE = re.compile(r"\d[.,]\d{2}(?!\d)")
_CLEAN_AMOUNT_RE = re.compile(r"(?:RD\$|US\$|[$€£])?\d{1,3}(?:([.,])\d{3})*(?!\1)[.,]\d{2}")
_CUT_AMOUNT_RE = re.compile(r"(?:RD\$|US\$|[$€£])\d{0,3}(?:,\d{3})*[.,]?|\d{1,3}(?:,\d{3})*[.,]")


def complete_amounts(image: np.ndarray, words: list[Word], settings: Settings) -> tuple[list[Word], int]:
    """Read again the amount of a totals row that was lost or cut: "TOTAL  RD$3" is printed as RD$3,506.28.

    Tesseract stops in the middle of some amounts at one size and reads them whole at another, so the cell is read at
    four sizes. The value that most readings agree on wins. The other checks still apply: a wrong one fails the sums.
    """
    amounts = [w for w in words if _WHOLE_AMOUNT_RE.search(w.text)]
    if not amounts:
        return words, 0
    edge = max(w.bbox.x1 for w in amounts)
    out, completed = list(words), 0
    for row in group_rows(words):
        fixed = repair_amounts(row)
        labels = [n for n, w in enumerate(fixed) if _TOTAL_LABEL_RE.search(w.text)]
        if any(_WHOLE_AMOUNT_RE.search(w.text) for w in fixed[labels[-1] if labels else 0 :]):
            continue
        cut = bool(_CUT_AMOUNT_RE.fullmatch(fixed[-1].text)) and len(fixed) > 1
        if not labels and not cut:
            continue
        label = fixed[labels[-1]] if labels else fixed[-2]
        size = label.bbox.height
        left, right = int(label.bbox.x1 + 0.5 * size), int(min(image.shape[1], edge + 0.6 * size))
        top, bottom = max(0, int(label.bbox.y0 - 0.4 * size)), int(label.bbox.y1 + 0.4 * size)
        crop = image[top:bottom, left:right]
        if right - left < 2 * size or not (crop < 150).any():
            continue
        # Leave the blank space out: only the cell at the right edge is read.
        columns = np.flatnonzero((crop < 150).any(axis=0))
        gaps = np.flatnonzero(np.diff(columns) > 1.5 * size)
        start = max(0, int(columns[gaps[-1] + 1] if len(gaps) else columns[0]) - int(0.4 * size))
        votes: dict[str, list[Word]] = {}
        for k in (2.0, 1.6, 1.3, 0.7):
            read = repair_amounts(_read_line(crop[:, start:], left + start, top, k, settings))
            for w in read:
                if _CLEAN_AMOUNT_RE.fullmatch(w.text):
                    votes.setdefault(w.text, []).append(w)
        if not votes:
            continue
        best = max(votes.values(), key=lambda ws: (len(ws), max(w.conf or 0 for w in ws)))
        gone = {id(w) for w in row if (w.bbox.x0 + w.bbox.x1) / 2 > left + start}
        out = [w for w in out if id(w) not in gone] + [max(best, key=lambda w: w.conf or 0)]
        completed += 1
    return out, completed


def _weight(words: list[Word]) -> float:
    return sum((w.conf or 0) * len(w.text) for w in words)


def _read_line(crop: np.ndarray, left: int, top: int, scale: float, settings: Settings) -> list[Word]:
    """OCR one line of text cut out at (left, top); boxes come back in page pixels."""
    border = 10
    img = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale != 1 else crop
    img = cv2.copyMakeBorder(img, border, border, border, border, cv2.BORDER_CONSTANT, value=255)
    d = pytesseract.image_to_data(img, lang=settings.tesseract_lang, config="--oem 1 --psm 7", output_type=Output.DICT)
    return [
        Word(
            text=t.strip(),
            bbox=BBox(
                x0=left + (d["left"][i] - border) / scale,
                y0=top + (d["top"][i] - border) / scale,
                x1=left + (d["left"][i] + d["width"][i] - border) / scale,
                y1=top + (d["top"][i] + d["height"][i] - border) / scale,
            ),
            conf=float(d["conf"][i]),
        )
        for i, t in enumerate(d["text"])
        if (t or "").strip() and float(d["conf"][i]) >= 30
    ]


def recover_missed_text(image: np.ndarray, words: list[Word], settings: Settings) -> tuple[list[Word], int]:
    """Read again every run of ink that the page pass skipped or was unsure about.

    Page segmentation drops whole cells of narrow tickets: the label "AIRPORT FEE" is read and its "111.95 E" is not.
    A missing amount is worse than a doubtful one, because no confidence score reports it. Here the ink itself says
    where text is; each run without a confident word is read alone as a single line.
    """
    heights = [w.bbox.height for w in words if (w.conf or 0) >= 70 and len(w.text) > 2]
    if len(heights) < 5:
        return words, 0
    size = float(np.median(heights))
    ink = (image < 150).astype(np.uint8)
    ink = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((1, max(3, int(size * 1.1))), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(ink)
    # Letters of a word can touch different closed runs, so merge what sits on one row and nearly touches.
    runs: list[list[float]] = []
    for x, y, w, h, _area in sorted(stats[1:count].tolist()):
        if not 0.45 * size <= h <= 1.9 * size:
            continue  # rules, specks, creases
        for r in runs:
            overlap = min(r[3], y + h) - max(r[1], y)
            alike = max(h, r[3] - r[1]) <= 1.6 * min(h, r[3] - r[1])  # not a title and the small print beside it
            if alike and x - r[2] < 0.7 * size and overlap > 0.5 * min(h, r[3] - r[1]):
                r[:] = [r[0], min(r[1], y), max(r[2], x + w), max(r[3], y + h)]
                break
        else:
            runs.append([x, y, x + w, y + h])

    recovered = 0
    out = list(words)
    for x0, y0, x1, y1 in runs:
        if x1 - x0 < 0.4 * size:
            continue
        inside = [
            w
            for w in out
            if y0 < (w.bbox.y0 + w.bbox.y1) / 2 < y1 and min(w.bbox.x1, x1) - max(w.bbox.x0, x0) > 0.5 * w.bbox.width
        ]
        covered = sum(min(w.bbox.x1, x1) - max(w.bbox.x0, x0) for w in inside if (w.conf or 0) >= 80)
        if covered >= 0.75 * (x1 - x0):
            continue
        pad = int(0.35 * size)
        left, top = max(0, int(x0) - pad), max(0, int(y0) - pad)
        crop = image[top : int(y1) + pad, left : int(x1) + pad]
        # Tesseract reads capitals of about 30 px best; big soft letters from a photo gain from being smaller.
        scales = (1.0, 30 / size) if size > 36 else (1.0,)
        found = max((_read_line(crop, left, top, k, settings) for k in scales), key=_weight)
        # The margin of the cut-out can show slivers of the rows above and below.
        found = [w for w in found if y0 < (w.bbox.y0 + w.bbox.y1) / 2 < y1 and w.bbox.height > 0.4 * (y1 - y0)]
        if not any(c.isalnum() for w in found for c in w.text):
            continue
        # Never trade a word that was read well for a new guess.
        text = "".join(w.text for w in found)
        if any((w.conf or 0) >= 85 and w.text not in text for w in inside):
            continue
        if _weight(found) > _weight(inside) * 1.05:
            gone = {id(w) for w in inside}
            out = [w for w in out if id(w) not in gone] + found
            recovered += 1
    return out, recovered


def _to_points(pre: Preprocessed, box: BBox, scale: float) -> BBox:
    x0, y0, x1, y1 = pre.to_original(box.x0, box.y0, box.x1, box.y1)
    return BBox(x0=x0 / scale, y0=y0 / scale, x1=x1 / scale, y1=y1 / scale)


def ocr_page(
    image: np.ndarray, page_no: int, scale: float, settings: Settings, photo: bool = False
) -> tuple[list[Line], PageQuality]:
    """Preprocess and OCR one rendered page.

    ``scale`` is pixels per PDF point (dpi / 72). Lines are assembled in the
    deskewed image (where text rows are horizontal) and then every box is mapped
    back to original-page points.
    """
    pre = preprocess(image, settings, orientation_fn=lambda g: detect_orientation(g, settings), photo=photo)
    raw = ocr_words(pre.image, settings)
    words = [Word(text=t, bbox=BBox(x0=b[0], y0=b[1], x1=b[2], y1=b[3]), conf=c) for t, b, c in raw]
    words, recovered = recover_missed_text(pre.image, words, settings)
    if recovered:
        pre.quality.steps.append(f"recovered_{recovered}_missed_segments")
    words, reread = reread_low_confidence(pre.image, words, settings)
    if reread:
        pre.quality.steps.append(f"reread_{reread}_low_conf_segments")
    words, completed = complete_amounts(pre.image, words, settings)
    if completed:
        pre.quality.steps.append(f"completed_{completed}_amounts")
    lines = assemble_lines(repair_amounts(words), page_no, "ocr")
    for line in lines:
        for w in line.words:
            w.bbox = _to_points(pre, w.bbox, scale)
        line.bbox = BBox.union([w.bbox for w in line.words]) or line.bbox
    confs = [c for _, _, c in raw]
    pre.quality.ocr_word_count = len(raw)
    pre.quality.ocr_mean_conf = round(sum(confs) / len(confs), 1) if confs else None
    return lines, pre.quality
