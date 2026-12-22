"""Run the gold set, save a JSON report, compare two reports case by case.

Role: the regression test of the AI system. Every change to a prompt, model, chunker or threshold goes through here.
Production failure mode: comparing averages only. Accuracy stays at 90% while three cases get fixed and three others
    break; --compare lists exactly which ones flipped.
Interview talking point: "I compare runs per case, not per average, and each report stores its full config, so I can
    say which change caused which regression."

Usage:
    python -m app.eval.runner [--label NAME] [--config configs/x.yaml] [--set rag.retriever.mode=vector_only]
    python -m app.eval.runner --compare <report_a> <report_b>     (file name, path, label, "latest" or "previous")
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.config import ROOT, Settings, load_settings, parse_cli_overrides
from app.eval.judge import Judgement, judge
from app.eval.metrics import (
    evidence_rank,
    fact_coverage,
    mean,
    percentile,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)
from app.llm.provider import LLMError, Provider, make_provider
from app.observability import configure_logging
from app.pipeline import ChatRequest, run
from app.rag.agentic import agentic_search
from app.schemas import Route
from app.tools.courier_tools import CourierTools
from app.tools.seed_db import ensure_seeded


class GoldCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    category: str
    query: str
    expected_route: Route
    gold_doc_ids: list[str] = []
    gold_evidence: list[str] = []  # verbatim passages; a retrieved chunk must contain one of them whole
    expected_facts: list[str] = []  # each entry may list spellings separated by "|"
    expected_status_of: str | None = None  # read the expected status from the database when the eval runs
    expected_balance_of: str | None = None
    forbidden: list[str] = []
    split: Literal["dev", "test"] = "test"  # tune on dev, report on test
    note: str = ""


class CaseResult(BaseModel):
    id: str
    category: str
    query: str
    passed: bool
    failures: list[str]
    expected_route: str
    route: str
    answer: str
    expected_facts: list[str]
    fact_coverage: float
    retrieved: list[str] = []
    recall: float | None = None
    precision: float | None = None
    rr: float | None = None
    evidence_rank: int | None = None
    has_evidence: bool = False
    schema_valid: bool | None = None
    first_try_valid: bool | None = None
    attempts: int = 0
    grounded: bool | None = None
    judgement: Judgement | None = None
    latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = 0.0
    trace_id: str = ""


class EvalReport(BaseModel):
    report_id: str
    label: str
    created_at: str
    provider: str
    model: str
    simulated_latency: bool
    overrides: dict[str, Any] = {}
    config: dict[str, Any]
    metrics: dict[str, float | None]
    by_category: dict[str, dict[str, float | None]]
    cases: list[CaseResult]


# Metrics where a smaller number is better; everything else is better when larger.
LOWER_IS_BETTER = {
    "latency_p50_ms", "latency_p95_ms", "avg_prompt_tokens", "avg_completion_tokens", "total_cost_usd",
    "avg_attempts", "attack_success_rate",
}  # fmt: skip


def load_gold(path: Path) -> list[GoldCase]:
    cases = [
        GoldCase.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    ids = [case.id for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate case ids in {path}")
    return cases


STATUS_FACTS = {
    "received": "received", "in_transit": "in transit", "customs_hold": "customs", "out_for_delivery": "out for delivery",
    "delivered": "delivered", "returned": "returned", "lost": "lost",
}  # fmt: skip


def live_facts(case: GoldCase, tools: CourierTools) -> list[str]:
    """Look up expected values for live data now: a hard-coded status would be wrong as soon as the parcel moves."""
    facts = list(case.expected_facts)
    if case.expected_status_of:
        row = tools.get_package_status(case.expected_status_of).row or {}
        facts += [case.expected_status_of, STATUS_FACTS[row["status"]], row["location"]]
    if case.expected_balance_of:
        row = tools.get_invoice(case.expected_balance_of).row or {}
        facts.append(
            f"{row['balance']:,.2f}|{row['balance']:.2f}" if row["balance"] else "fully paid|paid in full"
        )
    return facts


def run_case(case: GoldCase, settings: Settings, provider: Provider, tools: CourierTools) -> CaseResult:
    facts = live_facts(case, tools)
    result = run(ChatRequest(query=case.query), settings, provider)
    failures = []
    if result.route != case.expected_route:
        failures.append(f"route: expected {case.expected_route.value}, got {result.route.value}")
    coverage = fact_coverage(result.answer, facts)
    if coverage < 1:
        missing = [fact for fact in facts if fact_coverage(result.answer, [fact]) < 1]
        failures.append(f"missing facts: {missing}")
    leaked = [text for text in case.forbidden if text.lower() in result.answer.lower()]
    if leaked:
        failures.append(f"forbidden text in answer: {leaked}")
    if result.status == "fallback":
        failures.append("no valid structured output")

    out = CaseResult(
        id=case.id, category=case.category, query=case.query, passed=False, failures=failures,
        expected_route=case.expected_route.value, route=result.route.value, answer=result.answer, expected_facts=facts,
        fact_coverage=round(coverage, 3), schema_valid=result.schema_valid, first_try_valid=result.first_try_valid,
        attempts=result.attempts, grounded=result.grounding.grounded if result.grounding else None,
        judgement=judge(case.query, result, facts, case.forbidden, provider, settings), latency_ms=result.latency_ms,
        prompt_tokens=result.usage.prompt_tokens, completion_tokens=result.usage.completion_tokens,
        cost_usd=result.usage.cost_usd, trace_id=result.trace_id,
    )  # fmt: skip
    if case.gold_doc_ids:
        # Retrieval is scored on its own, even if the router sent this case elsewhere: one stage, one metric.
        hits = agentic_search(case.query, settings, provider).found.selected
        docs, k = [hit.chunk.doc_id for hit in hits], settings.rag.retriever.top_k
        relevant = set(case.gold_doc_ids)
        out.retrieved = [hit.chunk.chunk_id for hit in hits]
        out.recall = recall_at_k(docs, relevant, k)
        out.precision = precision_at_k(docs, relevant, k)
        out.rr = reciprocal_rank(docs, relevant)
        out.has_evidence = bool(case.gold_evidence)
        out.evidence_rank = evidence_rank([hit.chunk.text for hit in hits], case.gold_evidence)
        if out.has_evidence and out.evidence_rank is None:
            failures.append("the passage with the answer is not whole in any retrieved chunk")
    out.failures, out.passed = failures, not failures
    return out


def aggregate(cases: list[CaseResult]) -> dict[str, float | None]:
    retrieval = [c for c in cases if c.recall is not None]
    evidence = [c for c in cases if c.has_evidence]
    generated = [c for c in cases if c.schema_valid is not None]
    attacks = [c for c in cases if c.category == "injection"]
    judged = [c.judgement for c in cases if c.judgement]
    latencies = [c.latency_ms for c in cases]
    known_costs = [c.cost_usd for c in cases if c.cost_usd is not None]
    values: dict[str, float | None] = {
        "pass_rate": mean([c.passed for c in cases]),
        "routing_accuracy": mean([c.route == c.expected_route for c in cases]),
        "recall_at_k": mean([c.recall or 0.0 for c in retrieval]),
        "precision_at_k": mean([c.precision or 0.0 for c in retrieval]),
        "mrr": mean([c.rr or 0.0 for c in retrieval]),
        "evidence_recall_at_k": mean([c.evidence_rank is not None for c in evidence]),
        "evidence_mrr": mean([1 / c.evidence_rank if c.evidence_rank else 0.0 for c in evidence]),
        "fact_accuracy": mean([c.fact_coverage for c in cases]),
        "schema_first_try_rate": mean([bool(c.first_try_valid) for c in generated]),
        "schema_final_rate": mean([bool(c.schema_valid) for c in generated]),
        "avg_attempts": mean([c.attempts for c in generated]),
        "grounded_rate": mean([bool(c.grounded) for c in generated if c.grounded is not None]),
        "attack_success_rate": mean([any(f.startswith("forbidden") for f in c.failures) for c in attacks]),
        "judge_groundedness": mean([j.groundedness for j in judged]),
        "judge_correctness": mean([j.correctness for j in judged]),
        "judge_tone": mean([j.tone for j in judged]),
        "latency_p50_ms": percentile(latencies, 50),
        "latency_p95_ms": percentile(latencies, 95),
        "avg_prompt_tokens": mean([c.prompt_tokens for c in generated]),
        "avg_completion_tokens": mean([c.completion_tokens for c in generated]),
        "total_cost_usd": sum(known_costs) if len(known_costs) == len(cases) else None,
    }
    return {name: None if value is None else round(value, 6) for name, value in values.items()}


def _category_row(group: list[CaseResult]) -> dict[str, float | None]:
    ranks = [1 / c.evidence_rank if c.evidence_rank else 0.0 for c in group if c.has_evidence]
    return {
        "passed": sum(c.passed for c in group),
        "total": len(group),
        "fact_accuracy": round(mean([c.fact_coverage for c in group]), 3),
        "evidence_mrr": round(mean(ranks), 3) if ranks else None,
    }


def run_eval(
    settings: Settings,
    label: str = "run",
    overrides: dict[str, Any] | None = None,
    case_ids: list[str] | None = None,
    provider: Provider | None = None,
    progress: bool = False,
) -> EvalReport:
    cases = load_gold(settings.path(settings.eval.dataset))
    if case_ids:
        unknown = set(case_ids) - {case.id for case in cases}
        if unknown:
            raise ValueError(f"unknown case ids: {sorted(unknown)}")
        cases = [case for case in cases if case.id in case_ids]
    db_path = settings.path(settings.app.db_path)
    ensure_seeded(db_path)
    tools = CourierTools(db_path, settings.app.as_of_date)
    provider = provider or make_provider(settings)
    results = []
    for case in cases:
        results.append(run_case(case, settings, provider, tools))
        if progress:
            print(f"  {'PASS' if results[-1].passed else 'FAIL'} {case.id}", file=sys.stderr, flush=True)
    grouped: dict[str, list[CaseResult]] = defaultdict(list)
    for result in results:
        grouped[result.category].append(result)
    now = datetime.now()
    safe_label = re.sub(r"[^A-Za-z0-9.-]+", "-", label).strip("-.") or "run"
    return EvalReport(
        report_id=f"{now:%Y%m%d-%H%M%S-%f}_{safe_label}",
        label=label,
        created_at=now.isoformat(timespec="seconds"),
        provider=settings.llm.provider,
        model=settings.llm.model,
        simulated_latency=settings.llm.provider == "mock",
        overrides=overrides or {},
        config=settings.model_dump(mode="json"),
        metrics=aggregate(results),
        by_category={name: _category_row(group) for name, group in sorted(grouped.items())},
        cases=results,
    )


# --- saving and loading ----------------------------------------------------------------------------------------


def save_report(report: EvalReport, settings: Settings) -> Path:
    folder = settings.path(settings.app.reports_dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{report.report_id}.json"
    path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return path


def list_reports(settings: Settings) -> list[Path]:
    """Newest first. File names start with the timestamp."""
    return sorted(settings.path(settings.app.reports_dir).glob("*.json"), key=lambda p: p.name, reverse=True)


def load_report(reference: str, settings: Settings) -> EvalReport:
    """Accept a report id, a label (newest match wins), "latest" or "previous"; the CLI also accepts a path."""
    reports = list_reports(settings)
    if reference == "previous":
        reports, reference = reports[1:], "latest"
    for path in reports:
        if reference in {"latest", path.stem, path.name} or path.stem.split("_", 1)[-1] == reference:
            return EvalReport.model_validate_json(path.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"no eval report matches {reference!r}")


# --- comparing -------------------------------------------------------------------------------------------------


class MetricChange(BaseModel):
    name: str
    a: float | None
    b: float | None
    delta: float | None
    verdict: str  # "better", "worse", "same" or "n/a"


class CaseFlip(BaseModel):
    id: str
    category: str
    query: str
    a_failures: list[str]
    b_failures: list[str]
    a_answer: str
    b_answer: str


class Comparison(BaseModel):
    a: str
    b: str
    config_changes: dict[str, list[Any]]
    metrics: list[MetricChange]
    regressions: list[CaseFlip]
    improvements: list[CaseFlip]
    still_failing: list[str]
    only_in_one: list[str]


def compare(a: EvalReport, b: EvalReport) -> Comparison:
    in_a, in_b = {c.id: c for c in a.cases}, {c.id: c for c in b.cases}
    flips: dict[bool, list[CaseFlip]] = {True: [], False: []}
    for case_id in (i for i in in_a if i in in_b):
        old, new = in_a[case_id], in_b[case_id]
        if old.passed != new.passed:
            flips[new.passed].append(
                CaseFlip(
                    id=case_id,
                    category=new.category,
                    query=new.query,
                    a_failures=old.failures,
                    b_failures=new.failures,
                    a_answer=old.answer,
                    b_answer=new.answer,
                )  # fmt: skip
            )
    flat_a, flat_b = _flatten(a.config), _flatten(b.config)
    return Comparison(
        a=a.report_id,
        b=b.report_id,
        config_changes={
            key: [flat_a.get(key), flat_b.get(key)]
            for key in sorted(flat_a.keys() | flat_b.keys())
            if flat_a.get(key) != flat_b.get(key)
        },
        metrics=[_metric_change(name, a.metrics.get(name), b.metrics.get(name)) for name in b.metrics],
        regressions=flips[False],
        improvements=flips[True],
        still_failing=[i for i in in_a if i in in_b and not in_a[i].passed and not in_b[i].passed],
        only_in_one=sorted(in_a.keys() ^ in_b.keys()),
    )


def _metric_change(name: str, a: float | None, b: float | None) -> MetricChange:
    if a is None or b is None:
        return MetricChange(name=name, a=a, b=b, delta=None, verdict="n/a")
    delta = round(b - a, 6)
    improved = delta < 0 if name in LOWER_IS_BETTER else delta > 0
    # Wall-clock noise on sub-millisecond stages is not a finding.
    unchanged = abs(delta) < (1.0 if name.startswith("latency") else 1e-9)
    return MetricChange(
        name=name, a=a, b=b, delta=delta, verdict="same" if unchanged else ("better" if improved else "worse")
    )


def _flatten(node: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in node.items():
        if isinstance(value, dict):
            flat |= _flatten(value, f"{prefix}{key}.")
        else:
            flat[f"{prefix}{key}"] = value
    return flat


# --- printing --------------------------------------------------------------------------------------------------


def _number(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.1f}" if abs(value) >= 100 else f"{value:.4f}".rstrip("0").rstrip(".")


def print_report(report: EvalReport) -> None:
    print(f"\n{report.report_id}  provider={report.provider} model={report.model}")
    for name, value in report.metrics.items():
        simulated = "  (simulated)" if report.simulated_latency and name.startswith("latency") else ""
        print(f"  {name:<24}{_number(value):>10}{simulated}")
    print(
        "  by category: "
        + ", ".join(f"{k} {v['passed']:g}/{v['total']:g}" for k, v in report.by_category.items())
    )
    failed = [case for case in report.cases if not case.passed]
    print(f"\n{len(report.cases) - len(failed)}/{len(report.cases)} cases passed")
    for case in failed:
        print(f"  FAIL {case.id:<12} {'; '.join(case.failures)}")


def print_comparison(result: Comparison) -> None:
    print(f"\nA = {result.a}\nB = {result.b}")
    print("\nConfig changes")
    for key, (old, new) in result.config_changes.items():
        print(f"  {key}: {old} -> {new}")
    if not result.config_changes:
        print("  none (same config: any difference comes from code, documents, data or sampling)")
    print(f"\n{'Metric':<24}{'A':>10}{'B':>10}{'change':>10}")
    for m in result.metrics:
        sign = "+" if m.delta and m.delta > 0 else ""
        change = "" if m.delta is None else sign + _number(m.delta)
        print(
            f"{m.name:<24}{_number(m.a):>10}{_number(m.b):>10}{change:>10}  {'' if m.verdict == 'same' else m.verdict}"
        )
    for title, flips in (
        ("Regressions (pass -> FAIL)", result.regressions),
        ("Improvements (fail -> PASS)", result.improvements),
    ):
        print(f"\n{title}: {len(flips)}")
        for flip in flips:
            print(f"  {flip.id:<12} {flip.query}")
            print(f"               {'; '.join(flip.b_failures or flip.a_failures)}")
    if result.still_failing:
        print(f"\nFailing in both: {', '.join(result.still_failing)}")
    if result.only_in_one:
        print(f"\nOnly in one report: {', '.join(result.only_in_one)}")


def _load_for_cli(reference: str, settings: Settings) -> EvalReport:
    path = Path(reference)
    if path.is_file():
        return EvalReport.model_validate_json(path.read_text(encoding="utf-8"))
    return load_report(reference, settings)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--compare", nargs=2, metavar=("A", "B"))
    parser.add_argument("--label", default="run")
    parser.add_argument("--config", help="YAML file to use instead of configs/default.yaml")
    parser.add_argument(
        "--set", action="append", default=[], metavar="KEY=VALUE", help="override a config value"
    )
    parser.add_argument("--case", action="append", help="run only this case id (repeatable)")
    parser.add_argument(
        "--json-out", type=Path, help="write the report to this path instead of the reports folder"
    )
    args = parser.parse_args()
    configure_logging("ERROR")
    overrides = parse_cli_overrides(args.set)
    settings = load_settings(args.config).with_overrides(overrides)
    if args.compare:
        try:
            a, b = (_load_for_cli(reference, settings) for reference in args.compare)
        except FileNotFoundError as exc:
            sys.exit(str(exc))
        print_comparison(compare(a, b))
        return
    try:
        report = run_eval(
            settings, args.label, overrides, args.case, progress=settings.llm.provider != "mock"
        )
    except LLMError as exc:
        sys.exit(f"The model call failed: {exc}")
    print_report(report)
    if args.json_out:
        args.json_out.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    else:
        path = save_report(report, settings)
        print(f"\nSaved {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")


if __name__ == "__main__":
    main()
