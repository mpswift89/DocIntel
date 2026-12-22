"""The index: chunks + metadata + dense matrix + BM25, saved as files you can open.

Role: keep every representation of a chunk aligned by position: row i of vectors.npy is line i of chunks.jsonl.
Production failure mode: a partial re-ingest updates the vectors but not the text (or the other way round), so
    citations point at the wrong passage. Here the files are written to a new folder and swapped in together.
Interview talking point: "Brute-force cosine is exact and takes well under a millisecond for thousands of chunks.
    I move to an ANN index when latency measurements say so, and then I also have to measure its recall."
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from app.rag.bm25 import BM25
from app.rag.chunkers import Chunk

if TYPE_CHECKING:
    from app.rag.qdrant_store import QdrantStore


class Index:
    def __init__(self, chunks: list[Chunk], vectors: np.ndarray, bm25: BM25, meta: dict[str, Any]) -> None:
        if len(chunks) != len(vectors) or len(chunks) != bm25.size:
            raise ValueError(
                f"misaligned index: {len(chunks)} chunks, {len(vectors)} vectors, {bm25.size} BM25 rows"
            )
        self.chunks = chunks
        self.vectors = vectors
        self.bm25 = bm25
        self.meta = meta
        self.qdrant: QdrantStore | None = None  # set by ingest.get_index when rag.store.kind is qdrant

    def cosine(self, query_vector: np.ndarray) -> np.ndarray:
        # Both sides are unit length, so the dot product is the cosine similarity.
        # TRY CHANGING: skip the normalization in embeddings._unit and long chunks win only because they are long.
        return self.vectors @ query_vector

    def save(self, folder: Path) -> None:
        staging = folder.with_name(folder.name + ".new")
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        lines = "".join(chunk.model_dump_json() + "\n" for chunk in self.chunks)
        (staging / "chunks.jsonl").write_text(lines, encoding="utf-8")
        np.save(staging / "vectors.npy", self.vectors)
        (staging / "meta.json").write_text(json.dumps(self.meta, indent=2), encoding="utf-8")
        shutil.rmtree(folder, ignore_errors=True)
        staging.rename(folder)

    @classmethod
    def load(cls, folder: Path) -> Index:
        lines = (folder / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
        chunks = [Chunk.model_validate_json(line) for line in lines]
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        # BM25 is rebuilt from the text: it takes milliseconds and cannot drift away from chunks.jsonl.
        bm25 = BM25([chunk.text for chunk in chunks], **meta["bm25"])
        return cls(chunks, np.load(folder / "vectors.npy"), bm25, meta)
