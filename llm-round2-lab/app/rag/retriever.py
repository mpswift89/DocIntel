"""Candidate retrieval: vector_only, bm25_only or hybrid_rrf, with metadata pre-filtering.

Role: return a wide, cheap candidate list (fetch_k) that very likely contains the answer.
Production failure mode: the superseded 2025 policy is as similar to the question as the 2026 one. Similarity
    cannot know which is in force; only a metadata filter can.
Interview talking point: "Cosine and BM25 scores live on different scales, so I fuse ranks, not scores. RRF needs
    no calibration, and its k controls how much the top positions dominate."
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel

from app.config import RetrieverCfg
from app.rag.chunkers import Chunk
from app.rag.embeddings import Embedder
from app.rag.store import Index


class Hit(BaseModel):
    chunk: Chunk
    score: float  # the mode's own score, scaled to 0-1 so min_score has one meaning per mode
    vector_score: float | None = None
    vector_rank: int | None = None
    bm25_score: float | None = None
    bm25_rank: int | None = None
    rrf_score: float | None = None
    retrieval_rank: int = 0
    rerank_score: float | None = None
    final_rank: int = 0

    @property
    def rank_shift(self) -> int:
        """Positive = the reranker moved this chunk up."""
        return self.retrieval_rank - self.final_rank


class Retrieval(BaseModel):
    hits: list[Hit]
    eligible: int  # chunks left after the metadata filter
    filtered_out: int
    below_min_score: int


def reciprocal_rank_fusion(
    vector_ranking: list[int], bm25_ranking: list[int], k: int = 60, alpha: float = 0.5
) -> dict[int, float]:
    """score(d) = alpha / (k + rank_vector(d)) + (1 - alpha) / (k + rank_bm25(d)); a missing rank adds nothing."""
    fused: dict[int, float] = {}
    for weight, ranking in ((alpha, vector_ranking), (1 - alpha, bm25_ranking)):
        for rank, index in enumerate(ranking, start=1):
            # TRY CHANGING: k (rag.retriever.rrf_k) to 1. Rank 1 is now worth 1.5x rank 2 instead of 1.02x, so one
            # confident retriever can outvote the agreement of both.
            fused[index] = fused.get(index, 0.0) + weight / (k + rank)
    return fused


def eligible_indices(index: Index, as_of: date, only_current: bool, doc_types: list[str] | None) -> list[int]:
    """Metadata filter. Runs before ranking so filtered chunks cannot take up places in fetch_k."""
    keep = []
    for i, chunk in enumerate(index.chunks):
        if doc_types and chunk.doc_type not in doc_types:
            continue
        # TRY CHANGING: only_current to false in configs/default.yaml. The 2025 claims policy (7 days, US$50) then
        # competes with the 2026 one (15 days, US$100).
        if only_current and not _in_force(chunk, as_of):
            continue
        keep.append(i)
    return keep


def _in_force(chunk: Chunk, as_of: date) -> bool:
    return chunk.effective_date <= as_of and (chunk.superseded_on is None or as_of < chunk.superseded_on)


def retrieve(
    query: str,
    index: Index,
    embedder: Embedder,
    cfg: RetrieverCfg,
    as_of: date,
    doc_types: list[str] | None = None,
) -> Retrieval:
    allowed = eligible_indices(index, as_of, cfg.only_current, doc_types)
    allowed_set = set(allowed)
    # Never fewer candidates than the final top_k needs.
    fetch_k = max(cfg.fetch_k, cfg.top_k)

    vector_scores: dict[int, float] = {}
    if cfg.mode != "bm25_only":
        vector = embedder.embed([query])[0]
        if index.qdrant:
            # The database filters and ranks. A chunk that only BM25 found has no cosine here: Qdrant did not return it.
            vector_scores = index.qdrant.search(vector, fetch_k, as_of, cfg.only_current, doc_types)
        else:
            similarities = index.cosine(vector)
            # Embedding models can return slightly negative cosines for unrelated text; those are never candidates.
            vector_scores = {i: min(1.0, float(similarities[i])) for i in allowed if similarities[i] > 0}
    bm25_scores: dict[int, float] = {}
    if cfg.mode != "vector_only":
        bm25_scores = {i: score for i, score in index.bm25.scores(query).items() if i in allowed_set}

    vector_ranking = _top(vector_scores, fetch_k)
    bm25_ranking = _top(bm25_scores, fetch_k)
    vector_rank = {i: rank for rank, i in enumerate(vector_ranking, start=1)}
    bm25_rank = {i: rank for rank, i in enumerate(bm25_ranking, start=1)}

    rrf: dict[int, float] = {}
    if cfg.mode == "hybrid_rrf":
        rrf = reciprocal_rank_fusion(vector_ranking, bm25_ranking, cfg.rrf_k, cfg.alpha)
        # Divide by the best possible score (rank 1 in both lists). This is still a *rank* score: an irrelevant query
        # also has a rank-1 chunk, so min_score cannot detect "nothing relevant" in hybrid mode.
        final = {i: score * (cfg.rrf_k + 1) for i, score in rrf.items()}
    elif cfg.mode == "bm25_only":
        # BM25 has no upper bound. s / (s + 5) maps it to 0-1 and keeps the order.
        final = {i: bm25_scores[i] / (bm25_scores[i] + 5) for i in bm25_ranking}
    else:
        final = {i: vector_scores[i] for i in vector_ranking}

    ordered = _top(final, fetch_k)
    kept = [i for i in ordered if final[i] >= cfg.min_score]
    hits = [
        Hit(
            chunk=index.chunks[i],
            score=round(final[i], 6),
            vector_score=vector_scores.get(i),
            vector_rank=vector_rank.get(i),
            bm25_score=bm25_scores.get(i),
            bm25_rank=bm25_rank.get(i),
            rrf_score=rrf.get(i),
            retrieval_rank=rank,
            final_rank=rank,
        )
        for rank, i in enumerate(kept, start=1)
    ]
    return Retrieval(
        hits=hits,
        eligible=len(allowed),
        filtered_out=len(index.chunks) - len(allowed),
        below_min_score=len(ordered) - len(kept),
    )


def _top(scores: dict[int, float], k: int) -> list[int]:
    # Ties are broken by position so that results never depend on dictionary order.
    return sorted(scores, key=lambda i: (-scores[i], i))[:k]
