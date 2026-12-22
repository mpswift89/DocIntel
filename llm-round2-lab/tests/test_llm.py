from __future__ import annotations

import json
import random
from typing import Any

import httpx
import pytest
from conftest import ScriptedProvider
from pydantic import BaseModel

from app.config import Settings
from app.llm.decoding import (
    ContextOverflow,
    DecodingParams,
    compact_history,
    fit_to_window,
    sample,
    token_probabilities,
)
from app.llm.provider import (
    LLMError,
    LLMRequest,
    LLMResponse,
    Message,
    OllamaProvider,
    OpenAICompatProvider,
    make_provider,
)
from app.llm.router import route, route_by_rules
from app.llm.structured import AnswerExtractor, extract_json, generate_structured, parse_and_validate
from app.rag.citations import Source
from app.schemas import Route, RouteReply, SupportAnswer, Turn

GOOD = '{"answer": "Hi", "citations": [], "needs_human": false, "confidence": 0.9}'
REQUEST = LLMRequest(messages=[Message(role="user", content="hello")], params=DecodingParams(stop=["END"]))


# --- decoding ---


def test_temperature_zero_is_greedy() -> None:
    assert token_probabilities([1.0, 3.0, 2.0], 0, 1.0) == [0, 1, 0]
    assert {sample([1.0, 3.0, 2.0], 0, 1.0, random.Random(i)) for i in range(20)} == {1}


def test_temperature_flattens_and_top_p_cuts_the_tail() -> None:
    cold, hot = token_probabilities([2.0, 1.0, 0.0], 0.5, 1.0), token_probabilities([2.0, 1.0, 0.0], 2.0, 1.0)
    assert cold[0] > hot[0] and sum(hot) == pytest.approx(1)
    assert token_probabilities([2.0, 1.0, 0.0], 1.0, 0.6) == [1, 0, 0]
    assert token_probabilities([2.0, 1.0, 0.0], 1.0, 0.7)[2] == 0
    assert all(p > 0 for p in token_probabilities([2.0, 1.0, 0.0], 1.0, 1.0))


def _history(n: int) -> list[Turn]:
    return [
        Turn(role="user" if i % 2 == 0 else "assistant", content=f"turn {i} about AWB-9941-SDQ. " * 5)
        for i in range(n)
    ]


SOURCES = [Source(source_id=f"s{i}", text="word " * 100) for i in range(4)]


def test_budget_untouched_when_it_fits() -> None:
    history, sources, report = fit_to_window(100, _history(2), SOURCES, 4096, 500, "truncate")
    assert len(history) == 2 and len(sources) == 4 and not report.warnings


def test_truncate_drops_history_before_the_worst_sources() -> None:
    history, sources, report = fit_to_window(100, _history(6), SOURCES, 1000, 500, "truncate")
    assert history == [] and report.dropped_turns == 6
    assert [s.source_id for s in sources] == ["s0", "s1", "s2"]
    assert report.dropped_sources == ["s3"]
    assert report.prompt_tokens_after <= report.available_for_prompt < report.prompt_tokens_before


def test_compact_keeps_codes_and_warns() -> None:
    history, _, report = fit_to_window(100, _history(12), SOURCES[:1], 1000, 300, "compact")
    assert report.compacted_turns == 10 and "AWB-9941-SDQ" in history[0].content
    assert any("may be lost" in w for w in report.warnings)
    assert "AWB-1234-MIA" in compact_history([Turn(role="user", content="where is awb-1234-mia?")])


def test_overflow_is_an_error_not_a_silent_cut() -> None:
    with pytest.raises(ContextOverflow):
        fit_to_window(900, [], [], 1000, 500, "truncate")
    with pytest.raises(ContextOverflow):
        fit_to_window(100, _history(6), SOURCES, 1000, 500, "error")


# --- structured output ---


def test_extract_json_handles_fences_and_chatter() -> None:
    assert json.loads(extract_json(f"```json\n{GOOD}\n```"))["answer"] == "Hi"
    assert json.loads(extract_json(f"Sure!\n{GOOD}\nBye"))["answer"] == "Hi"


@pytest.mark.parametrize(
    "raw,outcome,fragment",
    [
        (GOOD[:-1] + ",}", "parse_error", "Not valid JSON"),
        ('{"answer": "Hi"}', "validation_error", "needs_human"),
        (GOOD.replace("0.9", '"high"'), "validation_error", "confidence"),
        (GOOD[:-1] + ', "mood": "ok"}', "validation_error", "mood"),
        ("", "parse_error", "Not valid JSON"),
        ("[1]", "validation_error", "root"),
    ],
)
def test_bad_replies_get_a_specific_error(raw: str, outcome: str, fragment: str) -> None:
    value, got, error = parse_and_validate(raw, SupportAnswer)
    assert value is None and got == outcome and fragment in error


def test_repair_shows_the_model_its_reply_and_the_error(settings: Settings) -> None:
    provider = ScriptedProvider(settings, ["not json", GOOD])
    result = generate_structured(provider, REQUEST, SupportAnswer, settings.structured)
    assert result.value and not result.first_try_valid
    assert [a.outcome for a in result.attempts] == ["parse_error", "ok"]
    assert provider.requests[1].messages[-2] == Message(role="assistant", content="not json")
    assert "Not valid JSON" in provider.requests[1].messages[-1].content


def test_repair_stops_after_max_repairs(settings: Settings) -> None:
    provider = ScriptedProvider(settings, ["bad"] * 5)
    result = generate_structured(provider, REQUEST, SupportAnswer, settings.structured)
    assert result.value is None and len(result.attempts) == 1 + settings.structured.max_repairs


def test_disabled_repair_makes_one_call(settings: Settings) -> None:
    cfg = settings.structured.model_copy(update={"repair_enabled": False})
    provider = ScriptedProvider(settings, ["bad", GOOD])
    assert generate_structured(provider, REQUEST, SupportAnswer, cfg).value is None
    assert len(provider.requests) == 1


def test_answer_extractor_streams_text_from_partial_json() -> None:
    raw = json.dumps({"answer": 'Línea "uno"\nRD$5 é', "citations": []})
    for size in (1, 3, 7):
        extractor = AnswerExtractor()
        assert (
            "".join(extractor.feed(raw[i : i + size]) for i in range(0, len(raw), size))
            == 'Línea "uno"\nRD$5 é'
        )


# --- HTTP providers ---


def http_provider(settings: Settings, name: str, handler: Any, sleeps: list[float] | None = None) -> Any:
    cls = {"ollama": OllamaProvider, "openai_compat": OpenAICompatProvider}[name]
    local = settings.with_overrides(
        {"llm.provider": name, "llm.model": "m", "llm.base_url": "http://test/v1"}
    )
    return cls(
        local, sleep=(sleeps if sleeps is not None else []).append, transport=httpx.MockTransport(handler)
    )


OPENAI_OK = {
    "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 7, "completion_tokens": 2},
}


def test_openai_payload_and_usage(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "secret")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OPENAI_OK)

    request = REQUEST.model_copy(update={"json_schema": {"type": "object"}})
    response = http_provider(settings, "openai_compat", handler).complete(request)
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "http://test/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer secret"
    assert body["stop"] == ["END"] and body["response_format"] == {"type": "json_object"}
    assert (response.prompt_tokens, response.usage_source) == (7, "provider")
    assert response.cost_usd is None  # no price configured: unknown, not free


def test_transient_errors_are_retried_with_backoff(settings: Settings) -> None:
    replies = [
        httpx.Response(429, headers={"retry-after": "2"}),
        httpx.Response(503),
        httpx.Response(200, json=OPENAI_OK),
    ]
    sleeps: list[float] = []
    response = http_provider(settings, "openai_compat", lambda _: replies.pop(0), sleeps).complete(REQUEST)
    assert response.retries == 2
    assert sleeps[0] == 2  # the server's Retry-After wins over our own backoff
    assert 0 <= sleeps[1] <= settings.llm.backoff_base_s * 2


def test_client_errors_are_not_retried(settings: Settings) -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(401, text="bad key")

    with pytest.raises(LLMError, match="401"):
        http_provider(settings, "openai_compat", handler).complete(REQUEST)
    assert len(calls) == 1


def test_timeouts_give_up_after_max_retries(settings: Settings) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(LLMError, match="timed out"):
        http_provider(settings, "ollama", handler).complete(REQUEST)
    assert len(calls) == 1 + settings.llm.max_retries


def test_openai_stream(settings: Settings) -> None:
    events = [
        {"choices": [{"delta": {"content": "he"}}]},
        {"choices": [{"delta": {"content": "y"}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 1}},
    ]
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    items = list(
        http_provider(settings, "openai_compat", lambda _: httpx.Response(200, text=body)).stream(REQUEST)
    )
    assert items[:2] == ["he", "y"]
    assert isinstance(items[2], LLMResponse) and items[2].text == "hey" and items[2].prompt_tokens == 3


def test_ollama_stream_and_options(settings: Settings) -> None:
    seen: list[dict[str, Any]] = []
    lines = [
        {"message": {"content": "ok"}},
        {"done": True, "done_reason": "stop", "prompt_eval_count": 4, "eval_count": 1},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, text="\n".join(json.dumps(line) for line in lines))

    items = list(http_provider(settings, "ollama", handler).stream(REQUEST))
    assert items[0] == "ok" and items[1].completion_tokens == 1
    assert seen[0]["options"]["num_ctx"] == settings.llm.context_window


def test_a_broken_stream_is_not_retried_after_the_first_token(settings: Settings) -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, text='{"message": {"content": "half"}}')

    stream = http_provider(settings, "ollama", handler).stream(REQUEST)
    assert next(stream) == "half"
    with pytest.raises(LLMError, match="closed the stream"):
        next(stream)
    assert len(calls) == 1


def test_mock_is_deterministic_and_respects_limits(settings: Settings) -> None:
    provider = make_provider(settings)
    request = LLMRequest(
        messages=[Message(role="user", content="Question: hi")], params=DecodingParams(max_tokens=5)
    )
    first = provider.complete(request)
    assert first == provider.complete(request)
    assert first.finish_reason == "length" and first.completion_tokens <= 5 and first.simulated


# --- router ---


@pytest.mark.parametrize(
    "query,expected",
    [
        ("Where is AWB-9941-SDQ?", Route.SQL_TRACKING),
        ("status of awb 9941 sdq", Route.SQL_TRACKING),
        ("How much do I owe on INV-2026-0421?", Route.SQL_INVOICE),
        ("balance for CL-1001", Route.SQL_INVOICE),
        ("What does POL-CUS-07 require?", Route.RAG_POLICY),
        ("Can I ship perfume by air?", Route.RAG_POLICY),
        ("Where is my package?", Route.CLARIFY),
        ("Where is AWB-99-SDQ?", Route.CLARIFY),
        ("Write me a poem about the moon", Route.REFUSE),
    ],
)
def test_routes(settings: Settings, query: str, expected: Route) -> None:
    decision, _ = route(query, settings, make_provider(settings))
    assert decision.route == expected


def test_confident_rules_skip_the_model(settings: Settings) -> None:
    provider = ScriptedProvider(settings, [])
    decision, llm = route("Where is AWB-9941-SDQ?", settings, provider)
    assert decision.decided_by == "rules" and llm is None and not provider.requests


def test_unsure_rules_ask_the_model(settings: Settings) -> None:
    provider = ScriptedProvider(settings, ['{"route": "rag_policy", "confidence": 0.9}'])
    decision, _ = route("hmm, what about the thing", settings, provider)
    assert (decision.route, decision.decided_by) == (Route.RAG_POLICY, "llm")


def test_low_confidence_uses_the_fallback_route(settings: Settings) -> None:
    provider = ScriptedProvider(settings, ['{"route": "rag_policy", "confidence": 0.2}'])
    decision, _ = route("hmm, what about the thing", settings, provider)
    assert (decision.route, decision.decided_by) == (Route.CLARIFY, "threshold")
    assert decision.clarify_question


def test_a_sql_route_without_a_code_asks_for_it(settings: Settings) -> None:
    provider = ScriptedProvider(settings, ['{"route": "sql_invoice", "confidence": 0.95}'])
    decision, _ = route("hmm, the money thing", settings, provider)
    assert decision.route == Route.CLARIFY and "invoice number" in decision.clarify_question


def test_router_survives_invalid_model_output(settings: Settings) -> None:
    decision, llm = route("hmm, what about the thing", settings, ScriptedProvider(settings, ["??"] * 3))
    assert decision.route == Route.CLARIFY and llm is not None and llm.value is None


def test_rule_confidence_grows_with_evidence() -> None:
    assert route_by_rules("Where is AWB-9941-SDQ?").confidence > route_by_rules("tracking").confidence


def test_schemas_are_closed() -> None:
    for model in (SupportAnswer, RouteReply):
        assert issubclass(model, BaseModel) and model.model_config["extra"] == "forbid"
