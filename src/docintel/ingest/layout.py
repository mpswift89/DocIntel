"""Assemble words into visual rows ("lines") with stable ids.

Both routes feed this function: PyMuPDF words (digital) and Tesseract words (OCR).
Grouping by geometry, instead of trusting each engine's own block order, keeps a
table row such as ``Widget A  2  $10.00  $20.00`` on one line. The LLM needs that to
pair each amount with its description.
"""

from __future__ import annotations

from statistics import median

from docintel.models import BBox, Line, LineSource, Word

# A gap wider than this many average character widths is rendered as two spaces,
# so the model can see column boundaries.
COLUMN_GAP_CHARS = 1.8


def _center_y(w: Word) -> float:
    return (w.bbox.y0 + w.bbox.y1) / 2


def group_rows(words: list[Word]) -> list[list[Word]]:
    rows: list[list[Word]] = []
    for w in sorted(words, key=_center_y):
        h = max(w.bbox.height, 1e-6)
        if rows:
            row = rows[-1]
            ry0 = median(x.bbox.y0 for x in row)
            ry1 = median(x.bbox.y1 for x in row)
            overlap = min(w.bbox.y1, ry1) - max(w.bbox.y0, ry0)
            if overlap >= 0.5 * min(h, max(ry1 - ry0, 1e-6)):
                row.append(w)
                continue
        rows.append([w])
    for row in rows:
        row.sort(key=lambda x: x.bbox.x0)
    rows.sort(key=lambda r: median(_center_y(x) for x in r))
    return rows


def _char_width(w: Word) -> float:
    return w.bbox.width / max(len(w.text), 1)


def is_column_gap(prev: Word, nxt: Word) -> bool:
    gap = nxt.bbox.x0 - prev.bbox.x1
    return gap > COLUMN_GAP_CHARS * (_char_width(prev) + _char_width(nxt)) / 2


def split_columns(row: list[Word]) -> list[list[Word]]:
    """Split one row (sorted by x) into column segments at wide gaps."""
    segments: list[list[Word]] = []
    for w in row:
        if segments and not is_column_gap(segments[-1][-1], w):
            segments[-1].append(w)
        else:
            segments.append([w])
    return segments


def assemble_lines(words: list[Word], page: int, source: LineSource) -> list[Line]:
    words = [w for w in words if w.text.strip()]
    lines: list[Line] = []
    for idx, row in enumerate(group_rows(words), start=1):
        text = ""
        spans: list[tuple[int, int]] = []
        prev: Word | None = None
        for w in row:
            if prev is not None:
                text += "  " if is_column_gap(prev, w) else " "
            start = len(text)
            text += w.text.strip()
            spans.append((start, len(text)))
            prev = w
        confs = [w.conf for w in row if w.conf is not None]
        lines.append(
            Line(
                id=f"p{page}-l{idx}",
                page=page,
                text=text,
                bbox=BBox.union([w.bbox for w in row]),  # type: ignore[arg-type]
                conf=round(sum(confs) / len(confs), 1) if confs else None,
                source=source,
                words=row,
                spans=spans,
            )
        )
    return lines
