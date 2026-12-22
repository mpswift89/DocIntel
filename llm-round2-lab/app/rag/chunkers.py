"""Three interchangeable chunkers: fixed_size, recursive_sentence, markdown_header.

Role: decide what one retrievable unit is. Everything downstream can only be as good as these boundaries.
Production failure mode: a boundary falls between "Perfume is accepted by air" and "up to 1 litre per parcel".
    Each half embeds well, neither half answers the question, and no prompt can repair that.
Interview talking point: "I choose chunk size by measuring evidence recall on a gold set, not by a rule of thumb.
    Structure-aware splitting first, a size limit second, overlap as insurance for the forced cuts."
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from pydantic import BaseModel

from app.text import split_sentences

# TRY CHANGING: set to False. Chunks lose the "Document > Section" line, so a chunk that says "limited to US$100
# per parcel" no longer says what is limited. Recall drops for questions that use words from the heading only.
PREPEND_HEADING = True


class Chunk(BaseModel):
    chunk_id: str
    doc_id: str
    title: str
    section: str
    doc_type: str
    effective_date: date
    superseded_on: date | None = None
    text: str
    words: int


@dataclass(frozen=True)
class Document:
    doc_id: str
    title: str
    doc_type: str
    effective_date: date
    body: str
    superseded_on: date | None = None


@dataclass(frozen=True)
class Piece:
    """A chunk before it gets its id and metadata."""

    section: str
    text: str


HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)


def fixed_size(doc: Document, size: int, overlap: int) -> list[Piece]:
    """Slide a window of `size` words. Fast and predictable, but blind to sentences and headings."""
    words = list(re.finditer(r"\S+", doc.body))
    headings = [(m.start(), m[2].strip()) for m in HEADING_RE.finditer(doc.body)]
    # TRY CHANGING: use `step = size` to remove the overlap: a fact cut by a boundary is then whole in no chunk.
    step = size - overlap
    pieces: list[Piece] = []
    for start in range(0, len(words), step):
        window = words[start : start + size]
        section = next((title for at, title in reversed(headings) if at <= window[0].start()), doc.title)
        pieces.append(Piece(section, doc.body[window[0].start() : window[-1].end()]))
        if start + size >= len(words):  # the window reached the end; another step would only repeat the tail
            break
    return pieces


def recursive_sentence(doc: Document, size: int, overlap: int) -> list[Piece]:
    """Pack whole sentences up to `size` words, crossing headings when there is room."""
    units: list[tuple[str, str]] = []
    section = doc.title
    for sentence in split_sentences(doc.body):
        heading = HEADING_RE.match(sentence)
        if heading:
            section = heading[2].strip()
        units.append((section, sentence))
    return _pack(units, size, overlap)


def markdown_header(doc: Document, size: int, overlap: int) -> list[Piece]:
    """Cut at headings first; only a section longer than `size` is split again by sentences."""
    pieces: list[Piece] = []
    for section, body in _sections(doc):
        units = [(section, sentence) for sentence in split_sentences(body)]
        for piece in _pack(units, size, overlap):
            text = f"{doc.title} > {section}\n{piece.text}" if PREPEND_HEADING else piece.text
            pieces.append(Piece(section, text))
    return pieces


CHUNKERS: dict[str, Callable[[Document, int, int], list[Piece]]] = {
    "fixed_size": fixed_size,
    "recursive_sentence": recursive_sentence,
    "markdown_header": markdown_header,
}


def chunk_document(doc: Document, strategy: str, size: int, overlap: int) -> list[Chunk]:
    if not 0 <= overlap < size:
        raise ValueError(f"overlap must be in [0, size); got size={size}, overlap={overlap}")
    return [
        Chunk(
            # Position-based ids are readable, but they shift when a document is edited. Store a content hash as well
            # if anything outside the index (saved answers, feedback) refers to chunks.
            chunk_id=f"{doc.doc_id}#{number:03d}",
            doc_id=doc.doc_id,
            title=doc.title,
            section=piece.section,
            doc_type=doc.doc_type,
            effective_date=doc.effective_date,
            superseded_on=doc.superseded_on,
            text=piece.text,
            words=len(piece.text.split()),
        )
        for number, piece in enumerate(CHUNKERS[strategy](doc, size, overlap))
    ]


def _sections(doc: Document) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    matches = list(HEADING_RE.finditer(doc.body))
    if not matches or matches[0].start() > 0:
        sections.append((doc.title, doc.body[: matches[0].start() if matches else None]))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else None
        sections.append((match[2].strip(), doc.body[match.end() : end]))
    return [(title, body) for title, body in sections if body.strip()]


def _pack(units: list[tuple[str, str]], size: int, overlap: int) -> list[Piece]:
    """Greedy packing: add sentences until the next one does not fit, then carry `overlap` words over."""
    pieces: list[Piece] = []
    current: list[tuple[str, str]] = []
    fresh = 0  # units in `current` that were not carried over from the previous chunk

    def flush() -> None:
        # A chunk belongs to the section of its first sentence that is not a heading.
        section = next((s for s, text in current if not HEADING_RE.match(text)), current[0][0])
        pieces.append(Piece(section, "\n".join(text for _, text in current)))

    for section, sentence in units:
        for part in _split_long(sentence, size):
            if fresh and _words(current) + len(part.split()) > size:
                flush()
                current = _tail(current, overlap)
                # The carried tail must leave room for the new sentence.
                while current and _words(current) + len(part.split()) > size:
                    current.pop(0)
                fresh = 0
            current.append((section, part))
            fresh += 1
    if fresh:
        flush()
    return pieces


def _words(units: list[tuple[str, str]]) -> int:
    return sum(len(text.split()) for _, text in units)


def _split_long(sentence: str, size: int) -> list[str]:
    words = sentence.split()
    return [" ".join(words[i : i + size]) for i in range(0, len(words), size)]


def _tail(units: list[tuple[str, str]], overlap: int) -> list[tuple[str, str]]:
    """The last whole sentences that fit in `overlap` words."""
    tail: list[tuple[str, str]] = []
    for unit in reversed(units):
        if _words([unit, *tail]) > overlap:
            break
        tail.insert(0, unit)
    return tail
