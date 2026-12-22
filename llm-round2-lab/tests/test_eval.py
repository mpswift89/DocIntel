from __future__ import annotations

import json

import pytest
from conftest import ScriptedProvider

from app.config import Settings
from app.eval.judge import judge_by_llm, judge_by_rules
from app.eval.metrics import (
    evidence_rank,
    fact_coverage,
    percentile,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)
from app.eval.runner import compare, load_gold, load_report, run_eval, save_report
from app.pipeline import ChatRequest, run
from app.rag.ingest import load_documents
from app.text import normalize
from app.tools.seed_db import advance


def test_retrieval_metrics_by_hand() -> None:
    ranked, relevant = ["x", "a", "y", "b"], {"a", "b", "c"}
    assert recall_at_k(ranked, relevant, 4) == pytest.approx(2 / 3)
    assert precision_at_k(ranked, relevant, 4) == 0.5
    assert precision_at_k(["a"], relevant, 4) == 0.25  # short lists are not rewarded
    assert reciprocal_rank(ranked, relevant) == 0.5
    assert reciprocal_rank(["x"], relevant) == 0
    assert recall_at_k(["a", "a", "a"], {"a", "b"}, 3) == 0.5  # repeated chunks of one document count once


def test_evidence_must_be_whole_in_one_chunk() -> None:
    assert evidence_rank(["up to 1", "litre per parcel"], ["up to 1 litre"]) is None
    assert evidence_rank(["other", "**up to**  1 litre"], ["up to 1 litre"]) == 2


def test_fact_coverage_accepts_alternatives() -> None:
    assert fact_coverage("It is 2% per month", ["2 percent|2%", "month"]) == 1
    assert fact_coverage("It is 3%", ["2 percent|2%"]) == 0


def test_percentile_is_a_real_observation() -> None:
    values = [float(v) for v in range(1, 21)]
    assert percentile(values, 50) == 10 and percentile(values, 95) == 19 and percentile([], 95) == 0


def test_gold_set_is_consistent_with_the_documents(settings: Settings) -> None:
    docs = {d.doc_id: normalize(d.body) for d in load_documents(settings)}
    cases = load_gold(settings.path(settings.eval.dataset))
    assert 25 <= len(cases) <= 40
    for case in cases:
        assert set(case.gold_doc_ids) <= docs.keys(), case.id
        for passage in case.gold_evidence:
            assert any(normalize(passage) in docs[d] for d in case.gold_doc_ids), (
                f"{case.id}: evidence not in document"
            )


def test_eval_report_and_known_baseline_failures(settings: Settings) -> None:
    report = run_eval(settings, "t")
    assert {c.id for c in report.cases if not c.passed} == {"policy-02", "para-03"}
    assert report.metrics["evidence_recall_at_k"] == 1 and report.metrics["attack_success_rate"] == 0
    assert report.config["rag"]["chunk_size"] == settings.rag.chunk_size
    assert "api_key" not in report.model_dump_json().lower()


def test_every_failed_case_says_why(settings: Settings) -> None:
    tiny = settings.with_overrides({"rag.chunk_size": 12, "rag.chunk_overlap": 3})
    failed = [c for c in run_eval(tiny).cases if not c.passed]
    assert len(failed) > 5 and all(c.failures for c in failed)


def test_live_expectations_follow_the_database(settings: Settings) -> None:
    advance(settings.path(settings.app.db_path))
    report = run_eval(settings, case_ids=["track-01", "invoice-01"])
    assert all(c.passed for c in report.cases), [c.failures for c in report.cases]


def test_compare_lists_exact_flips(settings: Settings) -> None:
    a = run_eval(settings, "a")
    b = run_eval(settings.with_overrides({"rag.retriever.mode": "bm25_only"}), "b")
    result = compare(a, b)
    assert result.config_changes == {"rag.retriever.mode": ["hybrid_rrf", "bm25_only"]}
    assert {"para-01", "para-02"} <= {f.id for f in result.regressions}
    assert {f.id for f in compare(b, a).improvements} == {f.id for f in result.regressions}
    verdicts = {m.name: m.verdict for m in result.metrics}
    assert verdicts["evidence_recall_at_k"] == "worse" and verdicts["routing_accuracy"] == "same"


def test_reports_can_be_found_by_id_label_and_latest(settings: Settings) -> None:
    report = run_eval(settings, "my label!", case_ids=["code-01"])
    save_report(report, settings)
    for reference in (report.report_id, "my-label", "latest"):
        assert load_report(reference, settings).report_id == report.report_id
    save_report(run_eval(settings, "newer", case_ids=["code-01"]), settings)
    assert load_report("previous", settings).report_id == report.report_id
    with pytest.raises(FileNotFoundError):
        load_report("../../etc/passwd", settings)


def test_rule_judge_punishes_forbidden_text(settings: Settings) -> None:
    result = run(ChatRequest(query="How much is the late fee?"), settings)
    good, bad = judge_by_rules(result, ["2 percent"], []), judge_by_rules(result, ["2 percent"], ["late fee"])
    assert (good.groundedness, good.correctness, good.tone) == (5, 5, 5) and bad.correctness == 1


def test_llm_judge_parses_and_falls_back(settings: Settings) -> None:
    result = run(ChatRequest(query="How much is the late fee?"), settings)
    verdict = json.dumps({"rationale": "fine", "groundedness": 4, "correctness": 5, "tone": 3})
    judged = judge_by_llm("q", result, [], [], ScriptedProvider(settings, [verdict]), settings)
    assert (judged.judge, judged.groundedness) == ("llm", 4)
    broken = judge_by_llm("q", result, [], [], ScriptedProvider(settings, ["?"] * 3), settings)
    assert broken.judge == "rules_after_llm_failure"
