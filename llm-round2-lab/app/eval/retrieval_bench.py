"""Keyword vs vector vs hybrid vs hybrid + reranker vs agentic, on the same questions: the table behind each decision.

Role: justify every component of the retrieval stage with a number, or remove it.
Production failure mode: a component is added because an article recommends it. It costs latency on every request and
    nobody ever measured whether it helps on this company's documents.
Interview talking point: "I tuned on 40 questions and report on 87 others. Next to each gain I show its confidence
    interval and its latency, and I look at the question types, because the average hides who loses."

Usage: LAB_CONFIG=configs/pro.yaml python -m app.eval.retrieval_bench [--split dev|test] [--write]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel

from app.config import ROOT, Settings, load_settings, parse_cli_overrides
from app.eval.metrics import mean, percentile
from app.eval.runner import GoldCase, load_gold
from app.llm.provider import LLMError, Provider, make_provider
from app.observability import configure_logging
from app.rag.agentic import agentic_search, strength
from app.rag.ingest import get_index
from app.text import normalize

OFF = {"rag.reranker.enabled": False, "rag.rewrite.enabled": False}
# TRY CHANGING: add a row, for example {"rag.retriever.alpha": 0.7} on top of the hybrid, and see if it earns its place.
CONFIGS: dict[str, dict[str, Any]] = {
    "keyword (BM25)": {"rag.retriever.mode": "bm25_only", **OFF},
    "vector": {"rag.retriever.mode": "vector_only", **OFF},
    "hybrid (RRF)": {"rag.retriever.mode": "hybrid_rrf", **OFF},
    "hybrid + reranker": {"rag.retriever.mode": "hybrid_rrf", "rag.rewrite.enabled": False},
    "hybrid + reranker + rewrite": {"rag.retriever.mode": "hybrid_rrf", "rag.rewrite.enabled": True},
}
DEPTH = 10  # how far down the list MRR looks


class Row(BaseModel):
    """One question under one configuration."""

    id: str
    category: str
    query: str
    recall: float | None  # share of the needed passages in the top_k; None when the documents have no answer
    first: bool  # the best chunk holds a needed passage
    rr: float
    strength: float
    ms: float
    rewritten_to: str = ""
    model_calls: int = 0


class Bench(BaseModel):
    created_on: str
    split: str
    embedder: str
    reranker: str
    store: str
    model: str
    documents: int
    chunks: int
    top_k: int
    rows: dict[str, list[Row]]


def passage_ranks(texts: list[str], evidence: list[str]) -> list[int | None]:
    """For each needed passage, the position of the first chunk that holds all of it."""
    chunks = [normalize(text) for text in texts]
    wanted = [normalize(passage) for passage in evidence]
    return [next((rank for rank, text in enumerate(chunks, 1) if p in text), None) for p in wanted]


def run_config(name: str, cases: list[GoldCase], settings: Settings, provider: Provider) -> list[Row]:
    local = settings.with_overrides(CONFIGS[name])
    top_k = local.rag.retriever.top_k
    agentic_search(
        "warm up", local.with_overrides({"rag.rewrite.enabled": False}), provider
    )  # loads the models
    rows = []
    for case in cases:
        looked = agentic_search(case.query, local, provider)
        found = looked.found
        ranks = passage_ranks([hit.chunk.text for hit in found.candidates[:DEPTH]], case.gold_evidence)
        best = min((rank for rank in ranks if rank), default=None)
        rows.append(
            Row(
                id=case.id,
                category=case.category,
                query=case.query,
                recall=mean([bool(rank and rank <= top_k) for rank in ranks]) if ranks else None,
                first=best == 1,
                rr=1 / best if best else 0.0,
                strength=round(strength(found), 4),
                ms=round(found.retrieve_ms + found.rerank_ms + looked.extra_ms, 2),
                rewritten_to=looked.steps[-1].query if looked.rewritten else "",
                model_calls=len(looked.responses),
            )
        )
    return rows


def run_bench(settings: Settings, split: str, provider: Provider | None = None) -> Bench:
    cases = [c for c in load_gold(settings.path(settings.eval.dataset)) if split in ("all", c.split)]
    if not cases:
        raise ValueError(f"no questions in split {split!r} of {settings.eval.dataset}")
    index = get_index(settings)
    corpus = [normalize(chunk.text) for chunk in index.chunks]
    cut = [c.id for c in cases for p in c.gold_evidence if not any(normalize(p) in text for text in corpus)]
    if cut:
        raise ValueError(
            f"no single chunk holds the answer of {cut}; retrieval cannot win. Change the chunking"
        )
    provider = provider or make_provider(settings)
    # The simulated model only knows a few words, so its rewrites would produce a number that means nothing.
    names = [name for name in CONFIGS if settings.llm.provider != "mock" or "rewrite" not in name]
    return Bench(
        created_on=date.today().isoformat(),
        split=split,
        embedder=index.meta["embedder"],
        reranker=settings.rag.reranker.model if settings.rag.reranker.kind == "cross_encoder" else "lexical",
        store=settings.rag.store.kind,
        model=settings.llm.model,
        documents=index.meta["documents"],
        chunks=len(index.chunks),
        top_k=settings.rag.retriever.top_k,
        rows={name: run_config(name, cases, settings, provider) for name in names},
    )


# --- statistics ------------------------------------------------------------------------------------------------


def interval(values: list[float], rounds: int = 5000) -> tuple[float, float]:
    """95% bootstrap interval of the mean: resample the questions, not the runs. The seed is fixed."""
    data = np.asarray(values, dtype=float)
    picks = np.random.default_rng(7).integers(0, len(data), size=(rounds, len(data)))
    low, high = np.percentile(data[picks].mean(axis=1), [2.5, 97.5])
    return float(low), float(high)


def gain(before: list[Row], after: list[Row]) -> tuple[float, float, float]:
    """Difference in recall and its interval. Paired: both searches answered the same questions."""
    changes = [
        (b.recall or 0) - (a.recall or 0) for a, b in zip(before, after, strict=True) if a.recall is not None
    ]
    return (mean(changes), *interval(changes))


# --- the table -------------------------------------------------------------------------------------------------


def tables(bench: Bench) -> str:
    answerable = {name: [r for r in rows if r.recall is not None] for name, rows in bench.rows.items()}
    count = len(next(iter(answerable.values())))
    k = bench.top_k
    lines = [
        f"{count} answerable questions of the **{bench.split}** split, {bench.documents} documents, {bench.chunks} chunks. "
        f"Embeddings `{bench.embedder}`, reranker `{bench.reranker}`, store `{bench.store}`"
        + (f", rewrites by `{bench.model}`" if any("rewrite" in name for name in bench.rows) else "")
        + f". Measured on {bench.created_on}.",
        "",
        f"| Search | Recall@{k} | 95% interval | Right chunk first | MRR@{DEPTH} | p50 ms | p95 ms |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, rows in answerable.items():
        recall = [r.recall or 0.0 for r in rows]
        low, high = interval(recall)
        ms = [r.ms for r in rows]
        lines.append(
            f"| {name} | **{mean(recall):.3f}** | {low:.2f} to {high:.2f} | {mean([r.first for r in rows]):.3f} | "
            f"{mean([r.rr for r in rows]):.3f} | {percentile(ms, 50):.1f} | {percentile(ms, 95):.1f} |"
        )
    names = list(answerable)
    lines += ["", f"What each step changed in Recall@{k}, on the same questions:", "", "| Step | Change | 95% interval | Verdict |", "|---|---|---|---|"]  # fmt: skip
    for old, new in zip(names, names[1:], strict=False):
        change, low, high = gain(answerable[old], answerable[new])
        verdict = (
            "real gain" if low > 0 else "real loss" if high < 0 else "not proven with this many questions"
        )
        lines.append(f"| {old} → {new} | {change:+.3f} | {low:+.2f} to {high:+.2f} | {verdict} |")
    groups: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for name, rows in answerable.items():
        for r in rows:
            groups[r.category][name].append(r.recall or 0.0)
    lines += ["", f"Recall@{k} by type of question:", "", "| Type | n | " + " | ".join(names) + " |", "|---|---|" + "---|" * len(names)]  # fmt: skip
    for category, by_name in groups.items():
        cells = " | ".join(f"{mean(by_name[name]):.2f}" for name in names)
        lines.append(f"| {category} | {len(by_name[names[0]])} | {cells} |")
    return "\n".join(lines)


def replace_block(path: Path, name: str, text: str) -> None:
    """Put generated text between `<!-- name -->` and `<!-- /name -->`, so numbers are never typed by hand."""
    current = path.read_text(encoding="utf-8")
    updated, count = re.subn(
        rf"(<!-- {name} -->\n).*?(<!-- /{name} -->)",
        lambda m: f"{m[1]}{text}\n{m[2]}",
        current,
        flags=re.DOTALL,
    )
    if count != 1:
        raise ValueError(f"{path.name}: expected one block named {name}, found {count}")
    path.write_text(updated, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--split", default="test", choices=["dev", "test", "all"])
    parser.add_argument(
        "--set", action="append", default=[], metavar="KEY=VALUE", help="override a config value"
    )
    parser.add_argument(
        "--write", action="store_true", help="save benchmarks/retrieval.json and BENCHMARKS.md"
    )
    parser.add_argument(
        "--misses", action="store_true", help="list the questions the last configuration misses"
    )
    args = parser.parse_args()
    configure_logging("ERROR")
    settings = load_settings().with_overrides(parse_cli_overrides(args.set))
    try:
        bench = run_bench(settings, args.split)
    except LLMError as exc:
        sys.exit(f"The model call failed: {exc}")
    print(tables(bench))
    if args.misses:
        for r in list(bench.rows.values())[-1]:
            if r.recall is not None and r.recall < 1:
                print(
                    f"  MISS {r.id:<14} strength {r.strength:.3f}  {r.query}  {r.rewritten_to and '-> ' + r.rewritten_to}"
                )
    if args.write:
        folder = ROOT / "benchmarks"
        folder.mkdir(exist_ok=True)
        (folder / "retrieval.json").write_text(
            json.dumps(bench.model_dump(mode="json"), indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        replace_block(ROOT / "BENCHMARKS.md", "retrieval", tables(bench))
        print("\nSaved benchmarks/retrieval.json and BENCHMARKS.md")


if __name__ == "__main__":
    main()
