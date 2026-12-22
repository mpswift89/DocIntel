"""Dense search in Qdrant: versioned collections, metadata filters pushed into the database.

Role: do what `Index.cosine` does, but in a vector database that several services share and that can grow.
Production failure mode: filtering after the search. You ask for the 10 nearest chunks, throw away the 8 that are not in
    force, and the prompt gets 2. The filter has to travel with the query, as it does here.
Interview talking point: "Qdrant gives me filtered search, replication and an ANN index. It does not give me better
    vectors: with the same embeddings and exact search, the ranking is the same as a NumPy dot product, and I test that."

Two ways to run it, chosen by `rag.store.url` (or QDRANT_URL):
  * blank: the engine runs inside this process and is filled from data/index at start. No server to install.
  * a URL: `make ingest` writes a new collection next to the live one, then moves the alias. No request ever sees half
    an index, and going back is one alias change.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

import numpy as np

from app.config import StoreCfg
from app.observability import log
from app.rag.chunkers import Chunk

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

BATCH = 256


class QdrantStore:
    """One collection. Point ids are chunk positions, so a result maps straight back to `Index.chunks`."""

    def __init__(self, client: QdrantClient, collection: str, server: bool = False) -> None:
        self.client = client
        self.collection = collection
        self.server = server

    def write(self, chunks: Sequence[Chunk], vectors: np.ndarray) -> None:
        from qdrant_client import models as m

        self.client.create_collection(
            self.collection,
            vectors_config=m.VectorParams(size=vectors.shape[1], distance=m.Distance.COSINE),
        )
        # Payload indexes come before the data: Qdrant then builds an ANN graph that stays connected under a filter.
        # The engine inside the process compares every vector, so it has no use for them.
        fields = {
            "doc_type": m.PayloadSchemaType.KEYWORD,
            "effective_date": m.PayloadSchemaType.DATETIME,
            "superseded_on": m.PayloadSchemaType.DATETIME,
        }
        for name, schema in fields.items() if self.server else ():
            self.client.create_payload_index(self.collection, name, schema)
        for start in range(0, len(chunks), BATCH):
            points = [
                m.PointStruct(id=start + i, vector=vectors[start + i].tolist(), payload=_payload(chunk))
                for i, chunk in enumerate(chunks[start : start + BATCH])
            ]
            self.client.upsert(self.collection, points, wait=True)

    def search(
        self, vector: np.ndarray, limit: int, as_of: date, only_current: bool, doc_types: list[str] | None
    ) -> dict[int, float]:
        """Chunk position -> cosine for the nearest eligible chunks."""
        found = self.client.query_points(
            self.collection,
            query=vector.tolist(),
            query_filter=_filter(as_of, only_current, doc_types),
            # TRY CHANGING: add `search_params=models.SearchParams(exact=True)` on a server with more than ~10,000
            # chunks and compare the results with and without it. The difference is the recall your ANN index costs.
            limit=limit,
            with_payload=False,
        )
        return {int(point.id): min(1.0, float(point.score)) for point in found.points if point.score > 0}


def _payload(chunk: Chunk) -> dict[str, Any]:
    # A missing date is left out instead of stored as null, so that "is empty" means "still in force".
    return chunk.model_dump(mode="json", exclude_none=True)


def _filter(as_of: date, only_current: bool, doc_types: list[str] | None) -> Any:
    """The same rule as retriever._in_force, written as a Qdrant filter."""
    from qdrant_client import models as m

    must: list[Any] = []
    if doc_types:
        must.append(m.FieldCondition(key="doc_type", match=m.MatchAny(any=doc_types)))
    if only_current:
        today = datetime(as_of.year, as_of.month, as_of.day, tzinfo=UTC)
        must.append(m.FieldCondition(key="effective_date", range=m.DatetimeRange(lte=today)))
        still_valid = m.FieldCondition(key="superseded_on", range=m.DatetimeRange(gt=today))
        must.append(
            m.Filter(should=[m.IsEmptyCondition(is_empty=m.PayloadField(key="superseded_on")), still_valid])
        )
    return m.Filter(must=must) if must else None


def connect(cfg: StoreCfg) -> QdrantClient:
    try:
        from qdrant_client import QdrantClient
    except ImportError as exc:
        raise RuntimeError(
            "rag.store.kind is qdrant but the package is missing. Run `make setup-rag`."
        ) from exc
    if not cfg.url:
        return QdrantClient(":memory:")
    # The key is read here and never stored in Settings, because Settings is copied into every eval report.
    return QdrantClient(url=cfg.url, api_key=os.environ.get("QDRANT_API_KEY") or None, timeout=10)


def version_name(cfg: StoreCfg, fingerprint: str) -> str:
    return f"{cfg.collection}-{fingerprint}"


def open_store(
    chunks: Sequence[Chunk],
    vectors: np.ndarray,
    cfg: StoreCfg,
    fingerprint: str,
    client: QdrantClient | None = None,
) -> QdrantStore:
    """The published collection of exactly this index, or a private one in memory when the server does not have it."""
    client = client or connect(cfg)
    store = QdrantStore(client, version_name(cfg, fingerprint), server=bool(cfg.url))
    if client.collection_exists(store.collection):
        if client.count(store.collection, exact=True).count == len(chunks):
            return store
        log.warning("qdrant_incomplete", collection=store.collection, hint="run `make ingest` again")
    if cfg.url:
        log.warning(
            "qdrant_not_published", collection=store.collection, hint="searching in memory; run `make ingest`"
        )
        store = QdrantStore(connect(cfg.model_copy(update={"url": ""})), store.collection)
    store.write(chunks, vectors)
    return store


def publish(
    chunks: Sequence[Chunk],
    vectors: np.ndarray,
    cfg: StoreCfg,
    fingerprint: str,
    client: QdrantClient | None = None,
) -> QdrantStore:
    """Write a new version, point the alias at it, and keep the previous version so that you can go back."""
    from qdrant_client import models as m

    client = client or connect(cfg)
    store = QdrantStore(client, version_name(cfg, fingerprint), server=bool(cfg.url))
    previous = live_version(client, cfg)
    if client.collection_exists(store.collection):
        if previous == store.collection and client.count(store.collection, exact=True).count == len(chunks):
            return store  # nothing changed
        client.delete_collection(store.collection)  # left over from an ingest that did not finish
    store.write(chunks, vectors)
    moves: list[Any] = []
    if previous:
        moves.append(m.DeleteAliasOperation(delete_alias=m.DeleteAlias(alias_name=cfg.collection)))
    moves.append(
        m.CreateAliasOperation(
            create_alias=m.CreateAlias(collection_name=store.collection, alias_name=cfg.collection)
        )
    )
    client.update_collection_aliases(moves)  # one atomic step for everybody who searches by alias
    # Only versions this function wrote: the configured name plus a 16-digit fingerprint.
    ours = re.compile(rf"{re.escape(cfg.collection)}-[0-9a-f]{{16}}")
    for item in client.get_collections().collections:
        if ours.fullmatch(item.name) and item.name not in {store.collection, previous}:
            client.delete_collection(item.name)
    return store


def live_version(client: QdrantClient, cfg: StoreCfg) -> str | None:
    aliases = client.get_aliases().aliases
    return next((a.collection_name for a in aliases if a.alias_name == cfg.collection), None)
