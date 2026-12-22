"""retrieve -> rerank -> cut to top_k, as one call shared by the pipeline, the debugger and the evals.

Role: guarantee that what you debug, what you evaluate and what customers get is the same code path.
Production failure mode: the notebook used for tuning has its own retrieval code, so its gains never reach users.
Interview talking point: "Retrieve wide, rerank narrow: fetch_k controls recall, top_k controls prompt cost."
"""

from __future__ import annotations

import time

from pydantic import BaseModel

from app.config import Settings
from app.rag.embeddings import make_embedder
from app.rag.ingest import get_index
from app.rag.reranker import RerankReport, rerank
from app.rag.retriever import Hit, Retrieval, retrieve


class SearchResult(BaseModel):
    selected: list[Hit]  # top_k, in prompt order
    candidates: list[Hit]  # everything the reranker saw, in final order
    retrieval: Retrieval
    reranker: RerankReport
    retrieve_ms: float
    rerank_ms: float
    index_meta: dict[str, object]


def search(query: str, settings: Settings, doc_types: list[str] | None = None) -> SearchResult:
    rag = settings.rag
    index = get_index(settings)
    t0 = time.perf_counter()
    found = retrieve(
        query, index, make_embedder(rag.embedding), rag.retriever, settings.app.as_of_date, doc_types
    )
    t1 = time.perf_counter()
    ordered, report = rerank(query, found.hits, index.bm25, rag.reranker)
    t2 = time.perf_counter()
    return SearchResult(
        selected=ordered[: rag.retriever.top_k],
        candidates=ordered,
        retrieval=found,
        reranker=report,
        retrieve_ms=round((t1 - t0) * 1000, 2),
        rerank_ms=round((t2 - t1) * 1000, 2),
        index_meta=index.meta,
    )
