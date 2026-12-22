"""Grounding: prove each extracted value is printed where the model says it is.

For each value the model returns (copied text + cited line ids):

  1. Look for it in the CITED lines, using a matcher for the field kind:
       money / percent  numeric tokens parsed with the document's decimal separator
       date             every date in the line parsed, compared as dates
       currency         symbols and ISO codes ($ -> USD, RD$ -> DOP, ...)
       text             fuzzy match over word windows (OCR noise tolerant)
     hit -> EXACT (or FUZZY for an approximate text match)
  2. Otherwise search EVERY line -> RELOCATED, and the citation is corrected
  3. Otherwise -> UNGROUNDED: the value is not in the document (likely hallucinated)

The citation's bbox is narrowed to the words that matched, so a review UI can
highlight "$1,234.50" itself rather than the whole row.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher

from docintel.config import Settings
from docintel.extract.normalize import (
    find_currencies,
    find_dates,
    find_numbers,
    norm_text,
    normalize_currency,
    parse_amount,
    parse_date,
    parse_percent,
)
from docintel.fields import FieldKind
from docintel.models import BBox, Citation, DocumentText, GroundingStatus, Line

FUZZY_MIN = 0.85
FUZZY_MIN_DESCRIPTION = 0.75


@dataclass
class Match:
    line: Line
    start: int
    end: int
    score: float  # 1.0 = exact


@dataclass
class GroundingResult:
    status: GroundingStatus
    citation: Citation | None
    issues: list[str]
    matched_conf: float | None = None  # min OCR confidence of the matched words


def span_words(line: Line, start: int, end: int) -> list[int]:
    return [i for i, (s, e) in enumerate(line.spans) if s < end and start < e]


def _same_words(value: str, printed: str) -> bool:
    """False when the value has a word that is not printed there: "PIANTINI / ANA MEJIA" is not "ANA MEJIA".

    A misread letter is fine, and so is a space that the OCR lost or added.
    """
    joined, words = printed.replace(" ", ""), printed.split()
    return all(
        w in joined or any(SequenceMatcher(None, w, p, autojunk=False).ratio() >= 0.6 for p in words)
        for w in value.split()
        if len(w) >= 4
    )


class Grounder:
    def __init__(self, doc: DocumentText, settings: Settings, decimal_hint: str):
        self.doc = doc
        self.lines = doc.lines
        self.by_id = doc.line_map()
        self.settings = settings
        self.hint = decimal_hint

    # -- matchers -----------------------------------------------------------------------

    def _match_number(self, target: Decimal, line: Line, absolute: bool) -> Match | None:
        for s, e, v in find_numbers(line.text, self.hint):
            if v == target or (absolute and abs(v) == abs(target)):
                return Match(line, s, e, 1.0)
        return None

    def _match_date(self, target: date, line: Line) -> Match | None:
        for s, e, d in find_dates(line.text, self.settings.date_order):
            if d == target:
                return Match(line, s, e, 1.0)
        return None

    def _match_currency(self, target: str, line: Line) -> Match | None:
        for s, e, code in find_currencies(line.text, self.settings.dollar_currency):
            if code == target:
                return Match(line, s, e, 1.0)
        return None

    def _match_text(self, value: str, line: Line, minimum: float) -> Match | None:
        target = norm_text(value)
        if not target or not line.spans:
            return None
        n_words = max(1, len(target.split()))
        best: Match | None = None
        for i in range(len(line.spans)):
            for j in range(i, min(len(line.spans), i + n_words + 2)):
                s, e = line.spans[i][0], line.spans[j][1]
                window = norm_text(line.text[s:e])
                if not window:
                    continue
                if window == target:
                    return Match(line, s, e, 1.0)
                sm = SequenceMatcher(None, target, window, autojunk=False)
                if sm.real_quick_ratio() < minimum or sm.quick_ratio() < minimum:
                    continue
                score = sm.ratio()
                if score < minimum or (best is not None and score <= best.score):
                    continue
                if minimum >= FUZZY_MIN and not _same_words(target, window):
                    continue
                best = Match(line, s, e, score)
        return best

    def match(self, kind: FieldKind, raw: str, line: Line, *, minimum: float = FUZZY_MIN) -> Match | None:
        if kind is FieldKind.MONEY:
            target = parse_amount(raw, self.hint)
            return self._match_number(target, line, absolute=True) if target is not None else None
        if kind is FieldKind.PERCENT:
            target = parse_percent(raw, self.hint)
            return self._match_number(target, line, absolute=False) if target is not None else None
        if kind is FieldKind.DATE:
            target = parse_date(raw, self.settings.date_order)
            if target is not None and (m := self._match_date(target, line)):
                return m
            return self._match_text(raw, line, minimum)
        if kind is FieldKind.CURRENCY:
            target = normalize_currency(raw, self.settings.dollar_currency)
            return self._match_currency(target, line) if target else None
        return self._match_text(raw, line, minimum)

    # -- public ---------------------------------------------------------------------------

    def citation_for(self, matches: list[Match]) -> tuple[Citation, float | None]:
        boxes: list[BBox] = []
        confs: list[float] = []
        for m in matches:
            idx = span_words(m.line, m.start, m.end)
            words = [m.line.words[i] for i in idx] if m.line.words else []
            boxes.extend(w.bbox for w in words)
            confs.extend(w.conf for w in words if w.conf is not None)
            if not words:
                boxes.append(m.line.bbox)
        lines = list(dict.fromkeys(m.line.id for m in matches))
        first = matches[0].line
        citation = Citation(
            line_ids=lines,
            page=first.page,
            text=" | ".join(self.by_id[i].text for i in lines),
            bbox=BBox.union(boxes),
        )
        return citation, (min(confs) if confs else None)

    def ground(self, kind: FieldKind, raw: str, cited_ids: list[str], *, minimum: float = FUZZY_MIN) -> GroundingResult:
        issues: list[str] = []
        unknown = [i for i in cited_ids if i not in self.by_id]
        if unknown:
            issues.append(f"cited unknown line id(s): {', '.join(unknown)}")
        cited = [self.by_id[i] for i in cited_ids if i in self.by_id]

        hits = [m for line in cited if (m := self.match(kind, raw, line, minimum=minimum))]
        if hits:
            best = max(hits, key=lambda m: m.score)
            status = GroundingStatus.EXACT if best.score >= 0.999 else GroundingStatus.FUZZY
            citation, conf = self.citation_for([best])
            if kind is FieldKind.CURRENCY:  # printed next to every amount: the clearest copy counts
                copies = [m for line in self.lines if (m := self.match(kind, raw, line))]
                conf = max((c for m in copies if (c := self.citation_for([m])[1]) is not None), default=conf)
            return GroundingResult(status, citation, issues, conf)

        # Relocation: same value printed elsewhere. Prefer the closest line to the
        # citation (same page, nearest line number) when it appears more than once.
        anchor = cited[0] if cited else None
        candidates = [m for line in self.lines if (m := self.match(kind, raw, line, minimum=minimum))]
        if candidates:

            def distance(m: Match) -> tuple[float, int]:
                if anchor is None:
                    return (-m.score, 0)
                return (-m.score, abs(self.lines.index(m.line) - self.lines.index(anchor)))

            best = min(candidates, key=distance)
            citation, conf = self.citation_for([best])
            where = ", ".join(cited_ids) if cited_ids else "no line"
            issues.append(f"value is printed on {best.line.id}, not on the cited {where}")
            return GroundingResult(GroundingStatus.RELOCATED, citation, issues, conf)

        issues.append(f'value "{raw}" was not found anywhere in the document')
        return GroundingResult(GroundingStatus.UNGROUNDED, None, issues, None)

    def ground_wrapped(self, raw: str, cited_ids: list[str], *, minimum: float) -> GroundingResult | None:
        """A description printed over up to four rows of its column, ending on or starting at a cited line."""
        target = norm_text(raw)
        cited = [i for i, line in enumerate(self.lines) if line.id in cited_ids]
        best: tuple[float, list[Line]] | None = None
        for at in cited:
            for first in range(max(0, at - 3), at + 1):
                for last in range(max(at, first + 1), min(len(self.lines), first + 4)):
                    rows = self.lines[first : last + 1]
                    text = norm_text(" ".join(r.text.split("  ")[0] for r in rows))
                    score = SequenceMatcher(None, target, text, autojunk=False).ratio()
                    if score >= minimum and (best is None or score > best[0]):
                        best = (score, rows)
        if best is None:
            return None
        score, rows = best
        citation, conf = self.citation_for([Match(r, 0, len(r.text.split("  ")[0]), score) for r in rows])
        status = GroundingStatus.EXACT if score >= 0.999 else GroundingStatus.FUZZY
        return GroundingResult(status, citation, [], conf)
