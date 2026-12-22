"""Retrieval, routing, schema and latency metrics in plain Python.

Role: turn "it feels better" into numbers for each stage of the pipeline.
Production failure mode: one end-to-end accuracy figure. It moves, and nobody knows whether routing, retrieval or
    generation moved it.
Interview talking point: "Recall@K limits what the generator can possibly get right, MRR shows whether the reranker
    earns its latency, and faithfulness is only meaningful once recall is good."
"""

from __future__ import annotations

import math

from app.text import normalize


def recall_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    """Share of the relevant documents that appear in the top k."""
    return len(relevant & set(ranked[:k])) / len(relevant) if relevant else 0.0


def precision_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    """Share of the top k that is relevant. Divides by k, so returning fewer results is not rewarded."""
    # TRY CHANGING: rag.retriever.top_k from 4 to 10. Recall can only rise and precision can only fall: every extra
    # chunk costs prompt tokens and adds distraction.
    return sum(doc in relevant for doc in ranked[:k]) / k if k else 0.0


def reciprocal_rank(ranked: list[str], relevant: set[str]) -> float:
    """1 / position of the first relevant result, 0 when there is none. MRR is the mean over all queries."""
    return next((1 / rank for rank, doc in enumerate(ranked, start=1) if doc in relevant), 0.0)


def evidence_rank(chunk_texts: list[str], evidence: list[str]) -> int | None:
    """Position of the first chunk that contains one whole evidence passage, or None.

    Document-level recall cannot see a bad chunk boundary: the right document is found while the sentence that answers
    the question is cut in half. This check fails in exactly that case.
    """
    wanted = [normalize(passage) for passage in evidence]
    for rank, text in enumerate(chunk_texts, start=1):
        if any(passage in normalize(text) for passage in wanted):
            return rank
    return None


def fact_coverage(answer: str, facts: list[str]) -> float:
    """Share of expected facts in the answer. "2 percent|2%" accepts either spelling."""
    if not facts:
        return 1.0
    text = normalize(answer)
    return sum(any(normalize(option) in text for option in fact.split("|")) for fact in facts) / len(facts)


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile: always a latency that some request really had."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0
