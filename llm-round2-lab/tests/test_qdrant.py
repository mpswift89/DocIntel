"""Qdrant must behave exactly like the exact NumPy search, only somewhere else."""

from __future__ import annotations

from datetime import date

import pytest

from app.config import Settings
from app.eval.runner import load_gold
from app.rag import qdrant_store
from app.rag.embeddings import make_embedder
from app.rag.ingest import get_index
from app.rag.qdrant_store import live_version, open_store, publish
from app.rag.retriever import retrieve
from app.rag.search import search

qdrant_client = pytest.importorskip("qdrant_client")

QDRANT = {"rag.store.kind": "qdrant"}


def ranking(settings: Settings, query: str, doc_types: list[str] | None = None) -> list[tuple[str, float]]:
    return [(h.chunk.chunk_id, round(h.score, 4)) for h in search(query, settings, doc_types).candidates]


@pytest.mark.parametrize("mode", ["vector_only", "hybrid_rrf"])
def test_same_ranking_as_the_exact_search(settings: Settings, mode: str) -> None:
    files = settings.with_overrides({"rag.retriever.mode": mode, "rag.reranker.enabled": False})
    for case in load_gold(settings.path(settings.eval.dataset))[:18]:
        assert ranking(files.with_overrides(QDRANT), case.query) == ranking(files, case.query), case.query


@pytest.mark.parametrize(
    ("as_of", "only_current", "doc_types"),
    [
        (date(2026, 12, 21), True, None),
        (date(2025, 6, 1), True, None),  # only the 2025 policy was in force
        (
            date(2026, 3, 1),
            True,
            ["claims"],
        ),  # the day of the change: the new one counts, the old one does not
        (date(2026, 2, 28), True, ["claims"]),
        (date(2026, 12, 21), False, ["claims", "billing"]),
    ],
)
def test_the_filter_is_the_same_rule(
    settings: Settings, as_of: date, only_current: bool, doc_types: list[str] | None
) -> None:
    cfg = settings.rag.retriever.model_copy(
        update={"mode": "vector_only", "fetch_k": 50, "only_current": only_current}
    )
    embedder = make_embedder(settings.rag.embedding)
    query = "claim for a damaged parcel"
    results = [
        [h.chunk.chunk_id for h in retrieve(query, get_index(s), embedder, cfg, as_of, doc_types).hits]
        for s in (settings, settings.with_overrides(QDRANT))
    ]
    assert results[0] and results[0] == results[1]


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
def test_publishing_moves_the_alias_and_keeps_one_version_to_go_back(settings: Settings) -> None:
    client = qdrant_client.QdrantClient(":memory:")
    cfg = settings.rag.store.model_copy(update={"kind": "qdrant", "url": "http://qdrant.test"})
    index = get_index(settings)
    client.create_collection(
        "palmera-policies-notes", vectors_config=qdrant_client.models.VectorParams(size=2, distance="Cosine")
    )
    versions = [f"{n:016x}" for n in (1, 2, 3)]
    for version in versions:
        publish(index.chunks, index.vectors, cfg, version, client)
        assert live_version(client, cfg) == f"palmera-policies-{version}"
        assert client.count("palmera-policies").count == len(index.chunks)  # the alias always answers
    names = {c.name for c in client.get_collections().collections}
    # The oldest version is gone, the previous one stays, and a collection of somebody else is never touched.
    assert names == {f"palmera-policies-{v}" for v in versions[1:]} | {"palmera-policies-notes"}


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
def test_a_server_without_this_version_is_not_trusted(settings: Settings) -> None:
    client = qdrant_client.QdrantClient(":memory:")
    cfg = settings.rag.store.model_copy(update={"kind": "qdrant", "url": "http://qdrant.test"})
    index = get_index(settings)
    publish(index.chunks[:5], index.vectors[:5], cfg, "a" * 16, client)
    missing = open_store(index.chunks, index.vectors, cfg, "b" * 16, client)
    incomplete = open_store(index.chunks, index.vectors, cfg, "a" * 16, client)
    for store in (missing, incomplete):
        assert store.client is not client and store.client.count(store.collection).count == len(index.chunks)


def test_the_missing_package_is_explained(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(__import__("sys").modules, "qdrant_client", None)
    with pytest.raises(RuntimeError, match="make setup-rag"):
        qdrant_store.connect(settings.rag.store)
