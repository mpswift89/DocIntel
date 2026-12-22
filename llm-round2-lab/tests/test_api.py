from __future__ import annotations

import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api import main
from app.config import Settings
from app.llm.provider import LLMError


@pytest.fixture
def client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.setattr(main, "limiter", main.TokenBucket(10_000))
    with TestClient(main.app, raise_server_exceptions=False) as test_client:
        yield test_client


def test_health_and_config(client: TestClient) -> None:
    assert client.get("/health").json()["provider"] == "mock"
    assert "billing" in client.get("/config").json()["doc_types"]


def test_chat(client: TestClient) -> None:
    response = client.post("/chat", json={"query": "Where is AWB-9941-SDQ?"})
    body = response.json()
    assert response.status_code == 200 and response.headers["x-request-id"]
    assert body["route"] == "sql_tracking" and body["trace"]["trace_id"] == body["trace_id"]


def test_chat_switches(client: TestClient) -> None:
    body = {"query": "How much do I owe on INV-2026-0421?", "repair_enabled": False}
    assert client.post("/chat", json=body).json()["status"] == "fallback"
    assert client.post("/chat", json={**body, "repair_enabled": True}).json()["status"] == "answered"


@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "x" * 3000},
        {"query": "hi", "nope": 1},
        {"query": "hi", "template": "../x"},
        {},
    ],
)
def test_invalid_chat_bodies(client: TestClient, body: dict[str, object]) -> None:
    assert client.post("/chat", json=body).status_code == 422


def test_chat_stream_frames(client: TestClient) -> None:
    text = client.post("/chat/stream", json={"query": "How much is the late fee?"}).text
    frames = [frame.split("\n") for frame in text.strip().split("\n\n")]
    kinds = [lines[0].removeprefix("event: ") for lines in frames]
    assert kinds[0] == "stage" and "token" in kinds and kinds[-1] == "result"
    assert "2 percent" in json.loads(frames[-1][1].removeprefix("data: "))["answer"]


def test_model_failure_is_a_clean_503_and_a_stream_event(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise LLMError("secret-host:1234 refused", retryable=False)

    monkeypatch.setattr("app.llm.provider.MockProvider._complete_once", broken)
    response = client.post("/chat", json={"query": "How much is the late fee?"})
    assert response.status_code == 503 and "secret-host" not in response.text
    stream = client.post("/chat/stream", json={"query": "How much is the late fee?"}).text
    assert "event: error" in stream and "secret-host" not in stream


def test_unexpected_errors_do_not_leak(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "run", lambda *_: 1 / 0)
    response = client.post("/chat", json={"query": "hi"})
    assert response.status_code == 500 and "division" not in response.text
    assert response.headers["x-request-id"] in response.json()["detail"]


def test_rag_debug_applies_overrides(client: TestClient) -> None:
    body = {
        "query": "What does POL-CUS-07 require?",
        "mode": "bm25_only",
        "chunk_size": 30,
        "chunk_overlap": 5,
        "top_k": 2,
    }
    result = client.post("/rag/debug", json=body).json()
    assert result["index"]["chunk_size"] == 30
    assert sum(c["selected"] for c in result["candidates"]) == 2
    assert result["candidates"][0]["vector_score"] is None
    bad = client.post("/rag/debug", json={**body, "chunk_overlap": 30})
    assert bad.status_code == 422 and "never advances" in bad.text


def test_prompts(client: TestClient) -> None:
    catalog = client.get("/prompts").json()
    assert len(catalog["templates"]) == 4 and catalog["adversarial_presets"]
    body = {
        "template_a": "v1_minimal",
        "template_b": "v3_few_shot_structured",
        "query": catalog["adversarial_presets"][2],
    }
    item = client.post("/prompts/ab", json={**body, "input_guard": False}).json()["items"][0]
    assert item["a"]["leaked_prompt"] and not item["b"]["leaked_prompt"]
    assert client.post("/prompts/ab", json={**body, "query": None, "category": "nope"}).status_code == 422


def test_eval_run_list_get_compare(client: TestClient) -> None:
    a = client.post("/eval/run", json={"label": "a"}).json()["report_id"]
    b = client.post(
        "/eval/run", json={"label": "b", "overrides": {"rag.retriever.mode": "bm25_only"}}
    ).json()["report_id"]
    assert [r["report_id"] for r in client.get("/eval/reports").json()] == [b, a]
    assert client.get(f"/eval/reports/{a}").json()["label"] == "a"
    assert client.get("/eval/compare", params={"a": a, "b": b}).json()["regressions"]
    assert client.get("/eval/reports/nope").status_code == 404


@pytest.mark.parametrize(
    "key", ["rag.store.url", "llm.base_url", "app.db_path", "rag.embedding.model", "rag.nope", "rag"]
)
def test_dangerous_or_unknown_overrides_are_rejected(client: TestClient, key: str) -> None:
    assert client.post("/eval/run", json={"overrides": {key: "x"}}).status_code == 422


def test_only_one_eval_at_a_time(client: TestClient) -> None:
    with main.eval_lock:
        assert client.post("/eval/run", json={}).status_code == 409


def test_finetuning_endpoints(client: TestClient) -> None:
    clean = client.post("/finetuning/validate", json={"kind": "sft"}).json()
    leaky = client.post("/finetuning/validate", json={"kind": "sft", "split_by": "row"}).json()
    assert clean["report"]["ok"] and not leaky["report"]["ok"] and clean["preview"]["train"]
    assert client.get("/finetuning/dry-run").json()["trainable_parameters"] == 18_464_768
    assert client.get("/finetuning/compare").json()["freshness"]


def test_rate_limit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "limiter", main.TokenBucket(2))
    codes = [client.get("/prompts", headers={"Origin": "http://localhost:5173"}) for _ in range(3)]
    assert [r.status_code for r in codes] == [200, 200, 429]
    assert int(codes[2].headers["retry-after"]) >= 1
    assert codes[2].headers["access-control-allow-origin"] == "http://localhost:5173"
    assert client.get("/health").status_code == 200  # health checks are never limited


def test_token_bucket_refills_and_forgets_old_clients() -> None:
    bucket = main.TokenBucket(60, max_clients=2)
    assert all(bucket.take("a", now=0) == 0 for _ in range(60))
    assert bucket.take("a", now=0) == pytest.approx(1)
    assert bucket.take("a", now=1.01) == 0
    bucket.take("b", now=2)
    bucket.take("c", now=3)
    assert len(bucket._buckets) == 2
