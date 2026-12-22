from __future__ import annotations

from datetime import date

import pytest

from app.config import load_settings
from app.rag import chunkers
from app.rag.chunkers import CHUNKERS, Document, chunk_document
from app.rag.ingest import load_documents

DOC = Document(
    doc_id="d", title="Guide", doc_type="shipping", effective_date=date(2026, 1, 1),
    body="# Guide\n\n## Air\nOne two three four five. Six seven eight nine ten.\n\n## Sea\nAlpha beta gamma. Delta epsilon.",
)  # fmt: skip


@pytest.mark.parametrize("name", list(CHUNKERS))
@pytest.mark.parametrize("size,overlap", [(5, 0), (12, 4), (90, 20), (800, 100)])
def test_no_text_is_lost(name: str, size: int, overlap: int) -> None:
    for doc in load_documents(load_settings()):
        chunks = chunk_document(doc, name, size, overlap)
        kept = {word for chunk in chunks for word in chunk.text.split()}
        body_words = {w for line in doc.body.splitlines() if not line.startswith("#") for w in line.split()}
        assert body_words <= kept
        assert len({c.chunk_id for c in chunks}) == len(chunks)


def test_fixed_size_overlap_repeats_exactly_that_many_words() -> None:
    chunks = [c.text.split() for c in chunk_document(DOC, "fixed_size", 6, 2)]
    for left, right in zip(chunks, chunks[1:], strict=False):
        assert left[-2:] == right[:2]
    assert all(len(words) <= 6 for words in chunks)


def test_fixed_size_has_no_redundant_tail_chunk() -> None:
    words = " ".join(f"w{i}" for i in range(10))
    doc = Document("d", "t", "x", date(2026, 1, 1), words)
    assert [c.text.split()[0] for c in chunk_document(doc, "fixed_size", 6, 2)] == ["w0", "w4"]


def test_overlap_rescues_a_fact_cut_by_the_boundary() -> None:
    doc = Document("d", "t", "x", date(2026, 1, 1), "a b c up to 1 litre d e f")
    without = [c.text for c in chunk_document(doc, "fixed_size", 5, 0)]
    with_overlap = [c.text for c in chunk_document(doc, "fixed_size", 5, 3)]
    assert not any("up to 1 litre" in text for text in without)
    assert any("up to 1 litre" in text for text in with_overlap)


def test_recursive_sentence_keeps_sentences_whole() -> None:
    lines = [line for c in chunk_document(DOC, "recursive_sentence", 12, 0) for line in c.text.splitlines()]
    assert "One two three four five." in lines and "Delta epsilon." in lines


def test_markdown_header_never_mixes_sections() -> None:
    chunks = chunk_document(DOC, "markdown_header", 90, 20)
    assert [c.section for c in chunks] == ["Air", "Sea"]
    assert chunks[0].text.startswith("Guide > Air\n")
    assert "Alpha" not in chunks[0].text


def test_heading_context_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunkers, "PREPEND_HEADING", False)
    assert not chunk_document(DOC, "markdown_header", 90, 20)[0].text.startswith("Guide >")


def test_overlap_must_be_smaller_than_the_chunk() -> None:
    with pytest.raises(ValueError, match="overlap"):
        chunk_document(DOC, "fixed_size", 5, 5)
    with pytest.raises(ValueError, match="never advances"):
        load_settings().with_overrides({"rag.chunk_size": 10, "rag.chunk_overlap": 10})
