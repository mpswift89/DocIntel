"""RAGAS metrics on real answers, judged by the model of your .env, with a control group for the judge.

Role: score what retrieval metrics cannot see. Did the answer stay within its sources? Did it answer the question?
Production failure mode: a judge that nobody tested. It gives 0.9 to everything, the team is happy, and a wrong amount in
    an answer would also have received 0.9. The control group here is made of answers I falsified on purpose.
Interview talking point: "Context recall and precision blame the retriever, faithfulness and relevancy blame the
    generator. Before I trust the judge, I check that its score falls when I change a number in a correct answer."

RAGAS is used here and nowhere else: the pipeline itself has no framework. The judge runs through app/llm/provider.py, so
the documents never leave the machine when the provider is Ollama.

Usage: LAB_CONFIG=configs/pro.yaml python -m app.eval.ragas_eval [--per-category 3] [--write]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import date
from typing import Any, TypeVar, cast

from pydantic import BaseModel

# RAGAS reports usage to its makers unless this is set before the import.
os.environ["RAGAS_DO_NOT_TRACK"] = "true"
try:
    from ragas.embeddings.base import BaseRagasEmbedding
    from ragas.llms.base import InstructorBaseRagasLLM
    from ragas.metrics.collections import AnswerRelevancy, ContextPrecision, ContextRecall, Faithfulness
except ImportError as exc:
    raise SystemExit("RAGAS is not installed. Run `make setup-rag`.") from exc

from app.config import ROOT, Settings, load_settings, parse_cli_overrides
from app.eval.metrics import fact_coverage, mean
from app.eval.retrieval_bench import CONFIGS, interval, replace_block
from app.eval.runner import GoldCase, load_gold
from app.llm.decoding import DecodingParams
from app.llm.provider import LLMError, LLMRequest, Message, Provider, make_provider
from app.llm.structured import generate_structured
from app.observability import configure_logging
from app.pipeline import ChatRequest, run
from app.rag.citations import makes_no_claim, strip_citations
from app.rag.embeddings import Embedder, make_embedder
from app.text import split_sentences

T = TypeVar("T", bound=BaseModel)
METRICS = ("faithfulness", "answer_relevancy", "context_precision", "context_recall")
COMPARED = ("keyword (BM25)", "hybrid + reranker + rewrite")


class JudgeError(RuntimeError):
    """The judge did not return valid JSON, not even after the repairs."""


class LabJudge(InstructorBaseRagasLLM):
    """RAGAS asks for typed objects; our structured-output loop already delivers them for every provider."""

    def __init__(self, provider: Provider, settings: Settings) -> None:
        self.provider = provider
        self.settings = settings
        self._known: dict[tuple[str, str], BaseModel] = {}

    def generate(self, prompt: str, response_model: type[T]) -> T:
        # At temperature 0 the same prompt gets the same verdict, and two configurations often give the same answer.
        key = (response_model.__name__, prompt)
        if key in self._known:
            return cast(T, self._known[key])
        # TRY CHANGING: temperature to 0.7 and run the same questions twice. If the scores move, a small difference between
        # two configurations means nothing.
        request = LLMRequest(
            messages=[Message(role="user", content=prompt)],
            params=DecodingParams(temperature=0.0, max_tokens=2000),
        )
        result = generate_structured(self.provider, request, response_model, self.settings.structured)
        if result.value is None:
            raise JudgeError(result.attempts[-1].error)
        self._known[key] = result.value
        return result.value

    async def agenerate(self, prompt: str, response_model: type[T]) -> T:
        return self.generate(prompt, response_model)


class LabEmbedding(BaseRagasEmbedding):
    def __init__(self, embedder: Embedder) -> None:
        super().__init__()
        self.embedder = embedder

    def embed_text(self, text: str, **_: Any) -> list[float]:
        return [float(x) for x in self.embedder.embed([text])[0]]

    async def aembed_text(self, text: str, **_: Any) -> list[float]:
        return self.embed_text(text)


class Scored(BaseModel):
    id: str
    category: str
    query: str
    status: str  # "answered", "clarify", "refused" or "fallback"
    answer: str
    sources: list[str] = []
    facts: float  # share of the expected facts in the answer, checked by code
    scores: dict[str, float | None] = {}  # None = the judge failed


class Control(BaseModel):
    """The same answer, once as the assistant wrote it and once with a wrong number."""

    id: str
    falsified: str
    honest_score: float
    falsified_score: float


class RagasReport(BaseModel):
    created_on: str
    model: str
    embedder: str
    rows: dict[str, list[Scored]]
    unanswerable: dict[str, list[Scored]]
    control: list[Control]
    minutes: float


def pick(cases: list[GoldCase], per_category: int) -> list[GoldCase]:
    """The first questions of each type, so that a short run still covers every type."""
    seen: Counter[str] = Counter()
    chosen = []
    for case in cases:
        if case.gold_evidence and seen[case.category] < per_category:
            seen[case.category] += 1
            chosen.append(case)
    return chosen


class Scorer:
    def __init__(self, settings: Settings, provider: Provider) -> None:
        judge = LabJudge(provider, settings)
        self.faithfulness = Faithfulness(llm=judge)
        # strictness = how many questions the judge derives from the answer. At temperature 0 they would all be the same.
        self.relevancy = AnswerRelevancy(
            llm=judge, embeddings=LabEmbedding(make_embedder(settings.rag.embedding)), strictness=1
        )
        self.precision = ContextPrecision(llm=judge)
        self.recall = ContextRecall(llm=judge)

    def faithful(self, question: str, answer: str, contexts: list[str]) -> float | None:
        claims = claims_only(answer)
        if not claims:
            return None
        return _value(
            lambda: self.faithfulness.ascore(
                user_input=question, response=claims, retrieved_contexts=contexts
            )
        )

    def score(self, case: GoldCase, answer: str, contexts: list[str]) -> dict[str, float | None]:
        question, reference = case.query, " ".join(case.gold_evidence)
        return {
            "faithfulness": self.faithful(question, answer, contexts),
            "answer_relevancy": _value(
                lambda: self.relevancy.ascore(user_input=question, response=claims_only(answer) or answer)
            ),
            "context_precision": _value(
                lambda: self.precision.ascore(
                    user_input=question, reference=reference, retrieved_contexts=contexts
                )
            ),
            "context_recall": _value(
                lambda: self.recall.ascore(
                    user_input=question, retrieved_contexts=contexts, reference=reference
                )
            ),
        }


def claims_only(answer: str) -> str:
    """The sentences that state something.

    RAGAS counts "Thank you for contacting us" as a statement that no document supports. With a polite assistant that
    alone pushed the faithfulness of correct answers down to about 0.5.
    """
    # TRY CHANGING: return `answer` as it is and compare the faithfulness. The answers are the same; only the ruler moved.
    return " ".join(s for s in split_sentences(answer) if not makes_no_claim(s))


def _value(call: Callable[[], Any]) -> float | None:
    try:
        value = float(asyncio.run(call()).value)
    except (JudgeError, ValueError):
        return None
    return round(value, 4) if value == value else None  # NaN: there was nothing to judge


def answer_case(case: GoldCase, settings: Settings, provider: Provider) -> tuple[Scored, list[str]]:
    result = run(ChatRequest(query=case.query), settings, provider)
    row = Scored(
        id=case.id,
        category=case.category,
        query=case.query,
        status=result.status,
        answer=strip_citations(result.answer),
        sources=[source.source_id for source in result.sources],
        facts=round(fact_coverage(result.answer, case.expected_facts), 3),
    )
    return row, [source.text for source in result.sources]


def falsify(answer: str) -> str | None:
    """Change the first number of an answer: a mistake that reads well and that a customer would believe."""
    changed, count = re.subn(r"\d+", lambda m: str(int(m[0]) * 3 + 1), answer, count=1)
    return changed if count else None


def run_ragas(
    settings: Settings, per_category: int, controls: int, provider: Provider | None = None
) -> RagasReport:
    started = time.perf_counter()
    provider = provider or make_provider(settings)
    held_out = [c for c in load_gold(settings.path(settings.eval.dataset)) if c.split == "test"]
    cases = pick(held_out, per_category)
    unknown = [c for c in held_out if not c.gold_evidence]
    scorer = Scorer(settings, provider)
    rows: dict[str, list[Scored]] = {}
    unanswerable: dict[str, list[Scored]] = {}
    control: list[Control] = []
    for name in COMPARED:
        local = settings.with_overrides(CONFIGS[name])
        rows[name] = []
        for case in cases:
            row, contexts = answer_case(case, local, provider)
            if row.status == "answered" and contexts:
                row.scores = scorer.score(case, row.answer, contexts)
                wrong = falsify(row.answer)
                honest = row.scores["faithfulness"]
                if name == COMPARED[-1] and len(control) < controls and wrong and honest:
                    score = scorer.faithful(case.query, wrong, contexts)
                    if score is not None:
                        control.append(
                            Control(id=case.id, falsified=wrong, honest_score=honest, falsified_score=score)
                        )
            rows[name].append(row)
            print(f"  {name}: {case.id} {row.status} {row.scores}", file=sys.stderr, flush=True)
        unanswerable[name] = [answer_case(case, local, provider)[0] for case in unknown]
    return RagasReport(
        created_on=date.today().isoformat(),
        model=settings.llm.model,
        embedder=make_embedder(settings.rag.embedding).name,
        rows=rows,
        unanswerable=unanswerable,
        control=control,
        minutes=round((time.perf_counter() - started) / 60, 1),
    )


def tables(report: RagasReport) -> str:
    names = list(report.rows)
    count = len(report.rows[names[0]])
    lines = [
        f"{count} questions of the test split, answered and judged by `{report.model}`; measured on {report.created_on} "
        f"in {report.minutes:g} minutes. In brackets: the 95% interval.",
        "",
        "| Metric | " + " | ".join(names) + " |",
        "|---|" + "---|" * len(names),
    ]
    for metric in METRICS:
        cells = []
        for name in names:
            values = [v for row in report.rows[name] if (v := row.scores.get(metric)) is not None]
            low, high = interval(values) if values else (0.0, 0.0)
            cells.append(f"**{mean(values):.2f}** ({low:.2f} to {high:.2f}), n={len(values)}")
        lines.append(f"| RAGAS {metric.replace('_', ' ')} | " + " | ".join(cells) + " |")
    facts = [f"**{mean([row.facts for row in report.rows[name]]):.2f}**, n={count}" for name in names]
    lines.append("| Expected facts in the answer (checked by code) | " + " | ".join(facts) + " |")
    said = []
    for name in names:
        group = report.unanswerable[name]
        said.append(f"{sum(row.facts == 1 or row.status != 'answered' for row in group)} of {len(group)}")
    lines.append("| Questions without an answer: did not invent one | " + " | ".join(said) + " |")
    if report.control:
        caught = sum(c.falsified_score < c.honest_score for c in report.control)
        lines += [
            "",
            f"**Is the judge any good?** I changed one number in {len(report.control)} correct answers and asked it again. "
            f"Faithfulness fell in {caught} of {len(report.control)}, from {mean([c.honest_score for c in report.control]):.2f} "
            f"to {mean([c.falsified_score for c in report.control]):.2f} on average.",
        ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--per-category", type=int, default=3)
    parser.add_argument("--controls", type=int, default=12, help="how many answers to falsify")
    parser.add_argument(
        "--set", action="append", default=[], metavar="KEY=VALUE", help="override a config value"
    )
    parser.add_argument("--write", action="store_true", help="save benchmarks/ragas.json and BENCHMARKS.md")
    args = parser.parse_args()
    configure_logging("ERROR")
    settings = load_settings().with_overrides(parse_cli_overrides(args.set))
    if settings.llm.provider == "mock":
        sys.exit(
            "RAGAS needs a real model: set LLM_PROVIDER and LLM_MODEL. A simulated judge would mean nothing."
        )
    try:
        report = run_ragas(settings, args.per_category, args.controls)
    except LLMError as exc:
        sys.exit(f"The model call failed: {exc}")
    print(tables(report))
    if args.write:
        folder = ROOT / "benchmarks"
        folder.mkdir(exist_ok=True)
        (folder / "ragas.json").write_text(
            json.dumps(report.model_dump(mode="json"), indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        replace_block(ROOT / "BENCHMARKS.md", "ragas", tables(report))
        print("\nSaved benchmarks/ragas.json and BENCHMARKS.md")


if __name__ == "__main__":
    main()
