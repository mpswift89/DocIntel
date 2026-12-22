"""Second-stage reranking: a cross-encoder when installed, a transparent lexical scorer otherwise.

Role: reorder ~20 cheap candidates with a slower, sharper scorer and keep only top_k for the prompt.
Production failure mode: reranking a list that never contained the answer. A reranker improves order (MRR); it
    cannot improve the recall of the candidate stage.
Interview talking point: "A bi-encoder embeds query and passage separately, so it is fast but approximate. A
    cross-encoder reads them together, which is too slow for the corpus and ideal for the top 20."
"""

from __future__ import annotations

import importlib.util
import math
from functools import lru_cache
from typing import Any

from pydantic import BaseModel

from app.config import RerankerCfg
from app.rag.bm25 import BM25
from app.rag.embeddings import load_model
from app.rag.retriever import Hit
from app.text import is_code, tokenize

# Lexical score = weighted sum of three signals, each between 0 and 1.
# TRY CHANGING: use 0.8, 0.2, 0.0. The reranker now ignores meaning, and a paraphrased question that shares no words
# with the right chunk falls to the bottom: a reranker can also make results worse.
COVERAGE_WEIGHT, PHRASE_WEIGHT, SEMANTIC_WEIGHT = 0.35, 0.10, 0.55

# TRY CHANGING: set to 1.0. An identifier then counts like any other rare word, and a chunk without the requested code
# can win because it happens to share two ordinary words with the question.
CODE_BOOST = 3.0


class RerankReport(BaseModel):
    kind: str  # what actually ran: "off", "lexical" or "cross_encoder"
    note: str = ""


def rerank(query: str, hits: list[Hit], bm25: BM25, cfg: RerankerCfg) -> tuple[list[Hit], RerankReport]:
    if not cfg.enabled:
        return hits, RerankReport(kind="off")
    report = RerankReport(kind=cfg.kind)
    if cfg.kind == "cross_encoder" and importlib.util.find_spec("sentence_transformers") is None:
        # Fall back, but say so: a silent fallback would make the next eval report lie about what was measured.
        report = RerankReport(
            kind="lexical", note="sentence-transformers is not installed; used the lexical reranker"
        )

    if report.kind == "cross_encoder":
        scores = _cross_encoder_scores(query, hits, cfg.model)
    else:
        scores = [lexical_score(query, hit, bm25) for hit in hits]

    scored = [
        hit.model_copy(update={"rerank_score": round(s, 6)}) for hit, s in zip(hits, scores, strict=True)
    ]
    kept = [hit for hit in scored if (hit.rerank_score or 0.0) >= cfg.min_score]
    # TRY CHANGING: sort by hit.retrieval_rank instead. The scores stay visible but the order no longer uses them.
    kept.sort(key=lambda hit: (-(hit.rerank_score or 0.0), hit.retrieval_rank))
    return [hit.model_copy(update={"final_rank": rank}) for rank, hit in enumerate(kept, start=1)], report


def lexical_score(query: str, hit: Hit, bm25: BM25) -> float:
    query_terms = tokenize(query)
    chunk_terms = tokenize(hit.chunk.text)
    if not query_terms:
        return 0.0
    present = set(chunk_terms)
    # Coverage: which share of the query's information (IDF mass) appears in the chunk at all?
    weights = {term: bm25.idf(term) * (CODE_BOOST if is_code(term) else 1.0) for term in query_terms}
    covered = sum(weight for term, weight in weights.items() if term in present)
    coverage = covered / sum(weights.values())
    # Phrase: which share of the query's adjacent word pairs is also adjacent in the chunk?
    query_pairs = set(zip(query_terms, query_terms[1:], strict=False))
    chunk_pairs = set(zip(chunk_terms, chunk_terms[1:], strict=False))
    phrase = len(query_pairs & chunk_pairs) / len(query_pairs) if query_pairs else 0.0
    # Semantic: the cosine, not the RRF score. RRF only says "this was ranked high", even when nothing was relevant;
    # the cosine says how close the match really is.
    semantic = hit.vector_score if hit.vector_score is not None else hit.score
    return COVERAGE_WEIGHT * coverage + PHRASE_WEIGHT * phrase + SEMANTIC_WEIGHT * semantic


@lru_cache(maxsize=2)
def _load_cross_encoder(model: str) -> Any:
    from sentence_transformers import CrossEncoder

    return load_model(CrossEncoder, model)


def _cross_encoder_scores(query: str, hits: list[Hit], model: str) -> list[float]:
    if not hits:
        return []
    raw = _load_cross_encoder(model).predict(
        [(query, hit.chunk.text) for hit in hits], show_progress_bar=False
    )
    # Models differ in whether predict() already applied a sigmoid. Only logits leave the 0-1 range.
    values = [float(value) for value in raw]
    if all(0 <= value <= 1 for value in values):
        return values
    return [1 / (1 + math.exp(-value)) for value in values]
