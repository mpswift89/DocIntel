"""Provider adapters, tested without a model: Ollama via httpx.MockTransport, Claude via a fake client."""

import json
from types import SimpleNamespace

import httpx
import pytest

from docintel.errors import LLMError, LLMOutputError, LLMRefusalError, LLMUnavailableError
from docintel.extract.prompts import build_system_prompt, build_user_prompt
from docintel.extract.schema import extraction_schema
from docintel.llm import Tier, create_provider
from docintel.llm.anthropic import FALLBACK_BETA, AnthropicProvider, estimate_cost
from docintel.llm.base import LLMRequest
from docintel.llm.ollama import OllamaProvider
from docintel.llm.rules import RulesProvider

from .conftest import INVOICE_ROWS, answer_for_invoice_rows, doc_from_rows, make_settings


def request(tier=Tier.FAST, doc=None):
    doc = doc or doc_from_rows(INVOICE_ROWS)
    return LLMRequest(system=build_system_prompt(), user=build_user_prompt(doc), schema=extraction_schema(),
                      tier=tier, document=doc)  # fmt: skip


# -- schema ------------------------------------------------------------------------------------


def _walk(node, path="$"):
    yield path, node
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, f"{path}[{i}]")


def test_schema_respects_structured_output_limits():
    """Claude structured outputs: additionalProperties false, all required, no unions or numeric constraints."""
    schema = extraction_schema()
    for path, node in _walk(schema):
        if not isinstance(node, dict):
            continue
        assert "oneOf" not in node and "anyOf" not in node, path
        assert not isinstance(node.get("type"), list), f"union type at {path}"
        for banned in ("minimum", "maximum", "minLength", "maxLength", "pattern"):
            assert banned not in node, f"{banned} at {path}"
        if node.get("type") == "object" and "properties" in node:
            assert node.get("additionalProperties") is False, path
            assert set(node["required"]) == set(node["properties"]), path
    assert len(json.dumps(schema)) < 16_000


def test_prompt_lists_line_ids_and_flags_low_confidence():
    user = build_user_prompt(doc_from_rows(["Total  $1.00", "blurry thing"], conf=55))
    assert "[p1-l1]" in user and "[p1-l2]" in user
    assert "OCR" in user
    feedback = build_user_prompt(doc_from_rows(["x"]), ["total: value not found"])
    assert "total: value not found" in feedback


# -- Ollama ------------------------------------------------------------------------------------------


def ollama(handler, **settings):
    s = make_settings(llm_provider="ollama", **settings)
    client = httpx.Client(base_url=s.ollama_base_url, transport=httpx.MockTransport(handler))
    return OllamaProvider(s, client=client)


def test_ollama_request_shape_and_parsing():
    seen = {}

    def handler(req: httpx.Request):
        seen.update(json.loads(req.content))
        body = {"message": {"content": json.dumps(answer_for_invoice_rows())}, "done_reason": "stop",
                "prompt_eval_count": 900, "eval_count": 300}  # fmt: skip
        return httpx.Response(200, json=body)

    p = ollama(handler)
    resp = p.complete_json(request(Tier.FAST))
    assert seen["model"] == "qwen4" and seen["stream"] is False
    assert seen["format"]["type"] == "object"
    assert seen["think"] is False
    assert seen["options"]["temperature"] == 0 and seen["options"]["num_ctx"] == 65536
    assert resp.data["document_type"] == "invoice"
    assert (resp.input_tokens, resp.output_tokens, resp.cost_usd) == (900, 300, 0.0)
    p.complete_json(request(Tier.STRONG))
    assert seen["think"] == "medium"
    assert p.supports_escalation


def test_ollama_same_tiers_disable_escalation():
    p = ollama(lambda r: httpx.Response(200), ollama_strong_think="false")
    assert not p.supports_escalation


def test_ollama_retries_without_think_for_non_thinking_models():
    calls = []

    def handler(req):
        body = json.loads(req.content)
        calls.append("think" in body)
        if "think" in body:
            return httpx.Response(400, json={"error": '"llama" does not support thinking'})
        return httpx.Response(200, json={"message": {"content": "{}"}, "done_reason": "stop"})

    ollama(handler).complete_json(request())
    assert calls == [True, False]


@pytest.mark.parametrize(
    ("response", "error", "text"),
    [
        (httpx.Response(404, json={"error": "model not found"}), LLMUnavailableError, "ollama pull"),
        (httpx.Response(500, text="boom"), LLMUnavailableError, None),
        (httpx.Response(400, text="bad"), LLMError, None),
        (httpx.Response(200, json={"message": {"content": "{not json"}}), LLMOutputError, None),
        (httpx.Response(200, json={"message": {"content": "{}"}, "done_reason": "length"}), LLMOutputError, None),
    ],
)
def test_ollama_error_mapping(response, error, text):
    with pytest.raises(error) as info:
        ollama(lambda r: response).complete_json(request())
    if text:
        assert text in (info.value.hint or "")


def test_ollama_unreachable_and_health():
    def down(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(LLMUnavailableError) as info:
        ollama(down).complete_json(request())
    assert "ollama serve" in info.value.hint
    assert ollama(down).health()["ok"] is False
    tags = {"models": [{"name": "qwen4:latest"}]}
    assert ollama(lambda r: httpx.Response(200, json=tags)).health() == {
        "provider": "ollama", "ok": True, "models": ["qwen4"], "missing": []
    }  # fmt: skip
    missing = ollama(lambda r: httpx.Response(200, json={"models": []})).health()
    assert missing["ok"] is False and missing["missing"] == ["qwen4"]


# -- Anthropic ---------------------------------------------------------------------------------------


class FakeMessages:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeClient:
    def __init__(self, response):
        self.messages = FakeMessages(response)
        self.beta = SimpleNamespace(messages=FakeMessages(response))


def claude_response(data=None, stop_reason="end_turn", model="claude-haiku-5-5"):
    text = json.dumps(data if data is not None else answer_for_invoice_rows())
    usage = SimpleNamespace(input_tokens=1200, output_tokens=400, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0)  # fmt: skip
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop_reason,
                           stop_details=None, usage=usage, model=model)  # fmt: skip


def test_claude_fast_tier_request_shape():
    client = FakeClient(claude_response())
    p = AnthropicProvider(make_settings(llm_provider="anthropic"), client=client)
    resp = p.complete_json(request(Tier.FAST))
    (kwargs,) = client.messages.calls
    assert not client.beta.messages.calls  # no server-side fallback for Haiku
    assert kwargs["model"] == "claude-haiku-5-5"
    assert kwargs["output_config"]["effort"] == "low"
    assert kwargs["output_config"]["format"]["type"] == "json_schema"
    assert kwargs["system"][0]["cache_control"] == {"type": "ephemeral"}
    for banned in ("temperature", "top_p", "top_k", "thinking"):
        assert banned not in kwargs  # sampling params return 400 on current models
    assert resp.data["document_type"] == "invoice"
    assert resp.cost_usd == pytest.approx(1200 * 0.10 / 1e6 + 400 * 0.50 / 1e6)


def test_claude_strong_tier_uses_sonnet_with_server_side_fallback():
    client = FakeClient(claude_response(model="claude-sonnet-5-5"))
    p = AnthropicProvider(make_settings(llm_provider="anthropic"), client=client)
    p.complete_json(request(Tier.STRONG))
    (kwargs,) = client.beta.messages.calls
    assert kwargs["model"] == "claude-sonnet-5-5"
    assert kwargs["betas"] == [FALLBACK_BETA] and kwargs["fallbacks"] == "default"
    assert kwargs["output_config"]["effort"] == "medium"
    off = FakeClient(claude_response())
    AnthropicProvider(make_settings(anthropic_server_fallbacks=False), client=off).complete_json(request(Tier.STRONG))
    assert off.messages.calls and not off.beta.messages.calls


def test_claude_refusal_and_truncation():
    p = AnthropicProvider(make_settings(), client=FakeClient(claude_response(stop_reason="refusal")))
    with pytest.raises(LLMRefusalError):
        p.complete_json(request())
    p = AnthropicProvider(make_settings(), client=FakeClient(claude_response(stop_reason="max_tokens")))
    with pytest.raises(LLMOutputError):
        p.complete_json(request())


def test_claude_error_mapping():
    import anthropic
    import httpx2

    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    auth = anthropic.AuthenticationError("bad key", response=httpx2.Response(401, request=req), body=None)
    with pytest.raises(LLMUnavailableError) as info:
        AnthropicProvider(make_settings(), client=FakeClient(auth)).complete_json(request())
    assert "ant auth login" in info.value.hint
    bad = anthropic.BadRequestError("schema too complex", response=httpx2.Response(400, request=req), body=None)
    with pytest.raises(LLMError):
        AnthropicProvider(make_settings(), client=FakeClient(bad)).complete_json(request())
    conn = anthropic.APIConnectionError(request=req)
    with pytest.raises(LLMUnavailableError):
        AnthropicProvider(make_settings(), client=FakeClient(conn)).complete_json(request())


def usage(inp, out, read=0, write=0):
    return SimpleNamespace(input_tokens=inp, output_tokens=out, cache_read_input_tokens=read,
                           cache_creation_input_tokens=write)  # fmt: skip


def test_cost_table():
    assert estimate_cost("claude-sonnet-5-5", usage(1_000_000, 1_000_000)) == pytest.approx(12.0)
    assert estimate_cost("claude-haiku-5-5", usage(50_000, 10_000)) == pytest.approx(0.005 + 0.005)
    # Haiku 5.5 switches to its long-prompt rate card above 100K prompt tokens
    assert estimate_cost("claude-haiku-5-5", usage(200_000, 0)) == pytest.approx(0.10)
    # cache reads bill at 0.1x, cache writes at 1.25x
    assert estimate_cost("claude-sonnet-5-5", usage(0, 0, read=1_000_000)) == pytest.approx(0.2)
    assert estimate_cost("claude-sonnet-5-5", usage(0, 0, write=1_000_000)) == pytest.approx(2.5)
    # unknown (e.g. a fallback model id) is priced like Sonnet rather than as free
    assert estimate_cost("some-new-model", usage(1_000_000, 0)) == pytest.approx(2.0)


# -- factory and rules ---------------------------------------------------------------------------


def test_factory_switches_on_one_setting(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-real")
    assert isinstance(create_provider(make_settings(llm_provider="ollama")), OllamaProvider)
    assert isinstance(create_provider(make_settings(llm_provider="anthropic")), AnthropicProvider)
    assert isinstance(create_provider(make_settings(llm_provider="rules")), RulesProvider)


def test_rules_provider_reads_the_sample_invoice():
    data = RulesProvider().complete_json(request()).data
    f = data["fields"]
    assert f["invoice_number"]["value"] == "INV-2026-0042"
    assert f["total"]["value"] == "$130.44" and f["total"]["line_ids"] == ["p1-l12"]
    assert f["tax_rate"]["value"] == "8.25%"
    assert len(data["line_items"]) == 2
