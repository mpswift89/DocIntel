"""Markdown files -> chunks -> vectors + BM25 -> data/index.

Role: the offline half of RAG. Change a chunking or embedding setting and this must run again.
Production failure mode: someone edits a policy or a setting and forgets to re-ingest; answers stay confidently old.
    The fingerprint below covers the documents, the settings and the chunking code, and marks the index as stale.
Interview talking point: "Updating RAG knowledge is an ingest job that takes seconds. That is the main reason to
    prefer it over fine-tuning for facts that change."

Usage: python -m app.rag.ingest [--set rag.chunk_size=40]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import threading
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from app.config import RagCfg, Settings, load_settings, parse_cli_overrides
from app.observability import log
from app.rag.bm25 import BM25
from app.rag.chunkers import Document, chunk_document
from app.rag.embeddings import make_embedder
from app.rag.qdrant_store import open_store, publish
from app.rag.store import Index
from app.tools.courier_tools import CourierTools, snapshot_as_text
from app.tools.seed_db import ensure_seeded

# TRY CHANGING: set to True (Lab 5). Package rows are frozen into the vector index at ingest time. Run
# `python -m app.tools.seed_db --advance` afterwards and RAG keeps quoting yesterday's status.
INDEX_LIVE_SNAPSHOT = False

# Editing one of these files changes what an index contains, so their source is part of the fingerprint.
CODE_FILES = (
    "app/rag/chunkers.py",
    "app/rag/embeddings.py",
    "app/rag/ingest.py",
    "app/rag/bm25.py",
    "app/text.py",
)


def parse_document(path: Path) -> Document:
    """Split YAML front matter from the Markdown body."""
    raw = path.read_text(encoding="utf-8")
    try:
        _, front, body = raw.split("---\n", 2)
        meta = yaml.safe_load(front)
        return Document(
            doc_id=meta["doc_id"],
            title=meta["title"],
            doc_type=meta["doc_type"],
            effective_date=meta["effective_date"],
            superseded_on=meta.get("superseded_on"),
            body=body.strip(),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(
            f"{path.name}: expected front matter with doc_id, title, doc_type, effective_date"
        ) from exc


def document_paths(settings: Settings) -> list[Path]:
    folders = [settings.app.docs_dir, *settings.app.extra_docs_dirs]
    return [path for folder in folders for path in sorted(settings.path(folder).glob("*.md"))]


def load_documents(settings: Settings) -> list[Document]:
    documents = [parse_document(path) for path in document_paths(settings)]
    if not documents:
        raise FileNotFoundError(f"no Markdown documents in {settings.path(settings.app.docs_dir)}")
    ids = Counter(document.doc_id for document in documents)
    repeated = sorted(doc_id for doc_id, count in ids.items() if count > 1)
    if repeated:
        raise ValueError(f"two documents share one doc_id, so their citations would be ambiguous: {repeated}")
    if INDEX_LIVE_SNAPSHOT:
        db_path = settings.path(settings.app.db_path)
        ensure_seeded(db_path)
        for code, text in snapshot_as_text(CourierTools(db_path, settings.app.as_of_date)):
            documents.append(
                Document(
                    f"live-{code}",
                    f"Package {code}",
                    "live_snapshot",
                    date(2026, 12, 21),
                    f"## Status\n{text}",
                )
            )
    return documents


def fingerprint(settings: Settings) -> str:
    rag = settings.rag
    parts: list[str] = [
        json.dumps(
            [
                rag.chunker,
                rag.chunk_size,
                rag.chunk_overlap,
                rag.embedding.model_dump(),
                rag.bm25.model_dump(),
            ]
        )
    ]
    files = [settings.path(name) for name in CODE_FILES]
    files += document_paths(settings)
    parts += [path.name + path.read_text(encoding="utf-8") for path in files]
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:16]


def build_index(documents: list[Document], rag: RagCfg, print_id: str = "") -> Index:
    chunks = [
        c for doc in documents for c in chunk_document(doc, rag.chunker, rag.chunk_size, rag.chunk_overlap)
    ]
    embedder = make_embedder(rag.embedding)
    texts = [chunk.text for chunk in chunks]
    meta: dict[str, Any] = {
        "fingerprint": print_id,
        "chunker": rag.chunker,
        "chunk_size": rag.chunk_size,
        "chunk_overlap": rag.chunk_overlap,
        "embedder": embedder.name,
        "bm25": rag.bm25.model_dump(),
        "documents": len(documents),
        "chunks": len(chunks),
    }
    return Index(chunks, embedder.embed(texts), BM25(texts, rag.bm25.k1, rag.bm25.b), meta)


def index_state(settings: Settings) -> str:
    """'fresh', 'stale' or 'missing' for the index on disk."""
    meta_path = settings.path(settings.app.index_dir) / "meta.json"
    if not meta_path.exists():
        return "missing"
    saved = json.loads(meta_path.read_text(encoding="utf-8")).get("fingerprint")
    return "fresh" if saved == fingerprint(settings) else "stale"


_CACHE: dict[str, Index] = {}
_CACHE_LIMIT = 16
_CACHE_LOCK = threading.Lock()


def get_index(settings: Settings) -> Index:
    """The saved index when it matches the current settings, documents and code; otherwise a temporary one.

    This never serves a stale index, which is what lets the RAG debugger try any chunk size without writing files.
    """
    print_id, store = fingerprint(settings), settings.rag.store
    key = f"{print_id} {store.model_dump_json()}"
    with _CACHE_LOCK:
        if key not in _CACHE:
            if index_state(settings) == "fresh":
                index = Index.load(settings.path(settings.app.index_dir))
            else:
                log.warning(
                    "index_not_on_disk",
                    hint="building in memory; `make ingest` persists it",
                    fingerprint=print_id,
                )
                index = build_index(load_documents(settings), settings.rag, print_id)
            index.meta["store"] = store.kind
            if store.kind == "qdrant":
                index.qdrant = open_store(index.chunks, index.vectors, store, print_id)
            if len(_CACHE) >= _CACHE_LIMIT:
                _CACHE.pop(next(iter(_CACHE)))  # oldest entry
            _CACHE[key] = index
        return _CACHE[key]


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--set", action="append", default=[], metavar="KEY=VALUE", help="override a config value"
    )
    args = parser.parse_args()
    settings = load_settings().with_overrides(parse_cli_overrides(args.set))
    index = build_index(load_documents(settings), settings.rag, fingerprint(settings))
    folder = settings.path(settings.app.index_dir)
    index.save(folder)
    store = settings.rag.store
    if store.kind == "qdrant" and store.url:
        live = publish(index.chunks, index.vectors, store, index.meta["fingerprint"])
        print(f"Published to {store.url}: {store.collection} -> {live.collection}")
    sizes = [chunk.words for chunk in index.chunks]
    print(f"Indexed {index.meta['documents']} documents into {len(index.chunks)} chunks -> {folder}")
    print(
        f"  chunker={index.meta['chunker']} size={index.meta['chunk_size']} overlap={index.meta['chunk_overlap']}"
    )
    print(f"  embedder={index.meta['embedder']} vectors={index.vectors.shape}")
    print(f"  words per chunk: min={min(sizes)} avg={sum(sizes) / len(sizes):.0f} max={max(sizes)}")
    print(f"  by type: {dict(Counter(chunk.doc_type for chunk in index.chunks))}")


if __name__ == "__main__":
    main()
