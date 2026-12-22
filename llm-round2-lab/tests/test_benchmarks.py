"""The benchmark is a measuring instrument, so the instrument is tested before its numbers are believed."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from app.config import ROOT, Settings, load_settings
from app.eval.retrieval_bench import (
    CONFIGS,
    Bench,
    Row,
    gain,
    interval,
    passage_ranks,
    replace_block,
    run_bench,
    tables,
)
from app.eval.runner import load_gold
from app.rag.ingest import load_documents
from app.text import normalize
from tests.conftest import ScriptedProvider

PRO = load_settings("configs/pro.yaml")


@pytest.fixture
def pro(settings: Settings) -> Settings:
    """The large document set and its questions, with the offline search."""
    return settings.with_overrides(
        {
            "app.extra_docs_dirs": PRO.app.extra_docs_dirs,
            "eval.dataset": PRO.eval.dataset,
            "rag.retriever.fetch_k": 20,
        }
    )


def test_every_answer_key_exists_in_the_documents(pro: Settings) -> None:
    documents = {d.doc_id: normalize(d.body) for d in load_documents(pro)}
    for case in load_gold(pro.path(pro.eval.dataset)):
        for passage in case.gold_evidence:
            assert any(normalize(passage) in documents[doc_id] for doc_id in case.gold_doc_ids), (
                case.id,
                passage,
            )


def test_questions_are_split_fairly(pro: Settings) -> None:
    cases = load_gold(pro.path(pro.eval.dataset))
    splits = {split: Counter(c.category for c in cases if c.split == split) for split in ("dev", "test")}
    assert set(splits["dev"]) == set(splits["test"])  # both splits have every type of question
    assert sum(splits["dev"].values()) < sum(splits["test"].values())
    assert len({c.query for c in cases}) == len(cases)


def test_two_documents_with_one_id_are_refused(pro: Settings, tmp_path: Path) -> None:
    copy = tmp_path / "copy.md"
    copy.write_text((ROOT / "data/docs/billing-terms.md").read_text("utf-8"), "utf-8")
    with pytest.raises(ValueError, match="billing-terms"):
        load_documents(pro.with_overrides({"app.extra_docs_dirs": [str(tmp_path)]}))


def test_passage_ranks() -> None:
    texts = ["The fee is\n2 percent.", "Storage is free.", "The fee is 2 percent."]
    assert passage_ranks(texts, ["the fee is 2 percent", "storage is free", "not there"]) == [1, 2, None]


def test_interval_and_paired_gain() -> None:
    assert interval([1.0] * 20) == (1.0, 1.0)
    low, high = interval([0.0, 1.0] * 20)
    assert 0.3 < low < 0.5 < high < 0.7

    def rows(values: list[float]) -> list[Row]:
        return [
            Row(id=str(i), category="x", query="q", recall=v, first=False, rr=0, strength=0, ms=1)
            for i, v in enumerate(values)
        ]

    # The same average difference, but one change is consistent and the other could be luck.
    assert gain(rows([0.0] * 20), rows([1.0] * 10 + [0.0] * 10))[1] > 0
    assert gain(rows([0.0] + [1.0] * 19), rows([1.0] + [1.0] * 19))[1] == 0


def test_the_bench_runs_offline_and_skips_the_simulated_rewrite(pro: Settings) -> None:
    bench = run_bench(pro, "dev", ScriptedProvider(pro, []))
    assert list(bench.rows) == [name for name in CONFIGS if "rewrite" not in name]
    text = tables(bench)
    assert "Recall@4" in text and "paraphrase" in text and "of the **dev** split" in text
    # Unanswerable questions have no passage to find, so they must not count as misses.
    assert "36 answerable questions" in text


def test_replace_block_only_touches_its_block(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text("a\n<!-- x -->\nold\n<!-- /x -->\nb\n", "utf-8")
    replace_block(page, "x", "new \\1")
    assert page.read_text("utf-8") == "a\n<!-- x -->\nnew \\1\n<!-- /x -->\nb\n"
    with pytest.raises(ValueError, match="expected one block"):
        replace_block(page, "y", "")


def test_the_published_table_comes_from_the_saved_run() -> None:
    saved = Bench.model_validate_json((ROOT / "benchmarks/retrieval.json").read_text("utf-8"))
    assert tables(saved) in (ROOT / "BENCHMARKS.md").read_text("utf-8")
    assert saved.split == "test" and saved.store == "qdrant" and saved.model != "mock-courier-1"


# --- RAGAS ---


def test_ragas_talks_to_our_provider(settings: Settings) -> None:
    pytest.importorskip("ragas")
    from app.eval import ragas_eval as r

    statements = json.dumps({"statements": ["The fee is 2 percent."]})
    verdicts = json.dumps(
        {"statements": [{"statement": "The fee is 2 percent.", "reason": "stated", "verdict": 1}]}
    )
    provider = ScriptedProvider(settings, [statements, verdicts])
    scorer = r.Scorer(settings, provider)
    answer = "Thank you for your question. The fee is 2 percent. Please reply here if you need anything else."
    assert scorer.faithful("What is the fee?", answer, ["The fee is 2 percent."]) == 1.0
    assert "Thank you" not in provider.requests[0].messages[0].content.split("What is the fee?")[-1]
    # The second time everything is known, so nothing is asked.
    assert scorer.faithful("What is the fee?", answer, ["The fee is 2 percent."]) == 1.0
    assert len(provider.requests) == 2
    assert scorer.faithful("Hi", "Thank you for your question.", ["x"]) is None  # nothing to judge


def test_falsified_answers_are_really_wrong() -> None:
    pytest.importorskip("ragas")
    from app.eval.ragas_eval import falsify

    assert falsify("Within 15 days, at most 2 times") == "Within 46 days, at most 2 times"
    assert falsify("No number here") is None
