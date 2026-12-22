from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from app.config import Settings
from app.rag import ingest
from app.rag.bm25 import BM25
from app.rag.embeddings import HashEmbedder, make_embedder
from app.rag.ingest import build_index, fingerprint, get_index, index_state, load_documents, parse_document
from app.rag.reranker import rerank
from app.rag.retriever import Hit, eligible_indices, reciprocal_rank_fusion
from app.rag.search import search
from app.rag.store import Index
from app.text import tokenize


def ids(settings: Settings, query: str, **retriever: object) -> list[str]:
    overrides: dict[str, object] = {f"rag.retriever.{k}": v for k, v in retriever.items()}
    overrides["rag.reranker.enabled"] = False
    return [h.chunk.chunk_id for h in search(query, settings.with_overrides(overrides)).selected]


# --- tokenizer and BM25 ---


def test_tokenizer_keeps_business_codes_whole() -> None:
    assert tokenize("Check pol-cus-07 and AWB-9941-SDQ, UN3481") == [
        "check",
        "pol-cus-07",
        "awb-9941-sdq",
        "un3481",
    ]
    assert tokenize("a 30-day gold-tier limit") == ["30", "day", "gold", "tier", "limit"]


def test_bm25_matches_a_hand_calculation() -> None:
    bm25 = BM25(["apple apple pear", "pear plum fig"], k1=1.5, b=0.75)
    # idf = ln(1 + (2 - 1 + 0.5) / (1 + 0.5)) = ln 2; both documents have average length.
    assert bm25.scores("apple") == {0: pytest.approx(np.log(2) * 2 * 2.5 / (2 + 1.5))}


def test_bm25_rare_terms_weigh_more_and_repetition_saturates() -> None:
    bm25 = BM25(["pear plum", "pear fig", "pear kiwi"])
    assert bm25.idf("plum") > bm25.idf("pear")
    one, many = BM25(["x a", "b c"]).scores("x")[0], BM25(["x " * 50, "b c"]).scores("x")[0]
    assert one < many < 3 * one


# --- reciprocal rank fusion ---


def test_rrf_formula() -> None:
    fused = reciprocal_rank_fusion([7, 3], [3, 9], k=60, alpha=0.5)
    assert fused[3] == pytest.approx(0.5 / 62 + 0.5 / 61)
    assert fused[7] == pytest.approx(0.5 / 61)
    assert max(fused, key=fused.__getitem__) == 3  # agreement of both lists beats a single first place


def test_rrf_small_k_lets_one_first_place_win() -> None:
    vector, bm25 = [1, 2, 3, 4, 5], [9, 8, 7, 6, 5]
    assert reciprocal_rank_fusion(vector, bm25, k=60)[5] > reciprocal_rank_fusion(vector, bm25, k=60)[1]
    assert reciprocal_rank_fusion(vector, bm25, k=1)[5] < reciprocal_rank_fusion(vector, bm25, k=1)[1]


@pytest.mark.parametrize("alpha,winner", [(1.0, 1), (0.0, 2)])
def test_rrf_alpha_extremes_pick_one_retriever(alpha: float, winner: int) -> None:
    fused = reciprocal_rank_fusion([1, 2], [2, 1], alpha=alpha)
    assert max(fused, key=fused.__getitem__) == winner


# --- BM25 vs vector behaviour on the real corpus ---


def test_exact_codes_need_bm25(settings: Settings) -> None:
    query = "What does POL-CUS-07 require?"
    assert "customs-codes#000" not in ids(settings, query, mode="vector_only")
    assert "customs-codes#000" in ids(settings, query, mode="bm25_only")
    assert "customs-codes#000" in ids(settings, query, mode="hybrid_rrf")


def test_paraphrases_need_vectors(settings: Settings) -> None:
    query = "My box arrived smashed, how long do I have to complain?"
    assert ids(settings, query, mode="vector_only")[0] == "claims-2026#000"
    assert "claims-2026#000" not in ids(settings, query, mode="bm25_only")


def test_hash_embeddings_blur_codes() -> None:
    a, b, other = HashEmbedder(512).embed(["POL-CUS-07", "POL-CUS-17", "perfume by air"])
    assert a @ b > 0.6 > a @ other


# --- metadata filter, thresholds ---


def test_superseded_policy_is_filtered_by_date(settings: Settings) -> None:
    query = "compensation without declared-value cover"
    assert not any(i.startswith("claims-2025") for i in ids(settings, query, top_k=10))
    assert any(i.startswith("claims-2025") for i in ids(settings, query, top_k=10, only_current=False))
    index = get_index(settings)
    in_2025 = eligible_indices(index, date(2025, 6, 1), True, None)
    assert {index.chunks[i].doc_id for i in in_2025} == {"claims-2025"}


def test_doc_type_filter(settings: Settings) -> None:
    found = search("fee", settings, ["billing"])
    assert {h.chunk.doc_type for h in found.candidates} == {"billing"}
    assert found.retrieval.eligible + found.retrieval.filtered_out == len(get_index(settings).chunks)


def test_min_score_removes_weak_hits(settings: Settings) -> None:
    strict = settings.with_overrides({"rag.retriever.mode": "vector_only", "rag.retriever.min_score": 0.5})
    found = search("How much is the late fee?", strict)
    assert found.retrieval.below_min_score > 0
    assert all(h.score >= 0.5 for h in found.candidates)


# --- reranker ---


def test_reranker_fixes_an_exact_code_query(settings: Settings) -> None:
    query = "Which documents does POL-CUS-17 ask for?"
    on = search(query, settings).selected[0]
    assert on.chunk.chunk_id == "customs-codes#001"
    assert on.rank_shift > 0
    assert ids(settings, query)[0] != "customs-codes#001"


def test_cross_encoder_fallback_is_reported(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.rag.reranker.importlib.util.find_spec", lambda _: None)
    cfg = settings.rag.reranker.model_copy(update={"kind": "cross_encoder"})
    index = get_index(settings)
    hits = [Hit(chunk=index.chunks[0], score=0.5, retrieval_rank=1)]
    _, report = rerank("late fee", hits, index.bm25, cfg)
    assert report.kind == "lexical" and "not installed" in report.note


# --- index lifecycle ---


def test_index_round_trip_gives_the_same_scores(settings: Settings, tmp_path: Path) -> None:
    index = build_index(load_documents(settings), settings.rag, "x")
    index.save(tmp_path / "saved")
    loaded = Index.load(tmp_path / "saved")
    assert loaded.chunks == index.chunks
    assert np.array_equal(loaded.vectors, index.vectors)
    assert loaded.bm25.scores("late fee") == index.bm25.scores("late fee")


def test_index_state_follows_settings_and_documents(settings: Settings, tmp_path: Path) -> None:
    assert index_state(settings) == "missing"
    build_index(load_documents(settings), settings.rag, fingerprint(settings)).save(
        Path(settings.app.index_dir)
    )
    assert index_state(settings) == "fresh"
    assert index_state(settings.with_overrides({"rag.chunk_size": 50})) == "stale"
    assert index_state(settings.with_overrides({"rag.retriever.top_k": 9})) == "fresh"  # a query-time setting


def test_a_stale_index_is_never_served(settings: Settings) -> None:
    build_index(load_documents(settings), settings.rag, fingerprint(settings)).save(
        Path(settings.app.index_dir)
    )
    small = get_index(settings.with_overrides({"rag.chunk_size": 30}))
    assert small.meta["chunk_size"] == 30


def test_misaligned_index_is_rejected(settings: Settings) -> None:
    index = get_index(settings)
    with pytest.raises(ValueError, match="misaligned"):
        Index(index.chunks, index.vectors[:-1], index.bm25, {})


def test_live_snapshot_switch(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "INDEX_LIVE_SNAPSHOT", True)
    assert any(d.doc_id == "live-AWB-9941-SDQ" for d in load_documents(settings))


def test_front_matter_errors_name_the_file(tmp_path: Path) -> None:
    path = tmp_path / "bad.md"
    path.write_text("# no front matter", encoding="utf-8")
    with pytest.raises(ValueError, match="bad.md"):
        parse_document(path)


def test_missing_semantic_package_is_explained(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.rag.embeddings.importlib.util.find_spec", lambda _: None)
    cfg = settings.rag.embedding.model_copy(update={"backend": "sentence_transformers", "dim": 77})
    with pytest.raises(RuntimeError, match="make setup-semantic"):
        make_embedder(cfg)
