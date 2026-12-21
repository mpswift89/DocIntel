"""Production adapter: Claude Haiku 5.5 (fast tier) + Claude Sonnet 5.5 (escalation).

Request shape (Anthropic SDK 2.x, API version 2026-10-21):
  * Structured outputs via ``output_config.format`` (json_schema). The API constrains
    decoding to the schema. The schema is union-free and fully required, which keeps
    it under the strict-schema limits (16 union-typed / 24 optional parameters).
  * ``output_config.effort`` per tier (Haiku 5.5 and Opus 5.5 default to medium, Sonnet
    5.5 to high). Adaptive thinking stays at its default (on); effort is the lever.
  * No ``temperature``/``top_p``: current models reject non-default sampling.
  * Native citations are NOT used: they cannot be combined with
    ``output_config.format`` (400). Grounding is done deterministically by the
    pipeline against line ids instead, which also works for Ollama.
  * The system prompt is identical for every document and carries ``cache_control``,
    so the prefix is cached once it reaches the model's minimum cacheable length.
  * Sonnet tier: server-side refusal fallback (beta ``server-side-fallback-2026-07-01``,
    ``fallbacks="default"``). Haiku has no server-side fallback. Toggle with
    DOCINTEL_ANTHROPIC_SERVER_FALLBACKS.

Credentials resolve the SDK's usual way: ANTHROPIC_API_KEY, or an ``ant auth login``
profile on a developer machine.
"""

from __future__ import annotations

import json
import time

from docintel.config import Settings
from docintel.errors import LLMError, LLMOutputError, LLMRefusalError, LLMUnavailableError
from docintel.llm.base import LLMProvider, LLMRequest, LLMResponse, Tier

# USD per million tokens (input, output). Source: Anthropic pricing, cached 2026-11.
# Haiku 5.5 has a second rate card for prompts over 100K tokens.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}
HAIKU_LONG_PROMPT = (0.50, 2.50)
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept fallbacks="default" (Haiku 5.5 has no server-side fallback).
FALLBACK_MODELS = {"claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5", "claude-fable-5-1", "claude-fable-5-2"}


def estimate_cost(model: str, usage) -> float:
    inp = int(getattr(usage, "input_tokens", 0) or 0)
    out = int(getattr(usage, "output_tokens", 0) or 0)
    cache_write = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    cache_read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    price_in, price_out = PRICES.get(model, PRICES["claude-sonnet-5-5"])
    if model == "claude-haiku-5-5" and inp + cache_write + cache_read > 100_000:
        price_in, price_out = HAIKU_LONG_PROMPT
    dollars = (inp + 1.25 * cache_write + 0.1 * cache_read) * price_in + out * price_out
    return round(dollars / 1_000_000, 6)


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, settings: Settings, client=None):
        self.settings = settings
        if client is None:
            import anthropic

            client = anthropic.Anthropic(
                timeout=settings.anthropic_timeout_s, max_retries=settings.anthropic_max_retries
            )
        self.client = client

    def model_for(self, tier: Tier) -> str:
        s = self.settings
        return s.anthropic_fast_model if tier is Tier.FAST else s.anthropic_strong_model

    def _effort_for(self, tier: Tier) -> str:
        s = self.settings
        return s.anthropic_fast_effort if tier is Tier.FAST else s.anthropic_strong_effort

    def complete_json(self, request: LLMRequest) -> LLMResponse:
        import anthropic

        model = self.model_for(request.tier)
        kwargs: dict = {
            "model": model,
            "max_tokens": self.settings.anthropic_max_tokens,
            "system": [{"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": request.user}],
            "output_config": {
                "effort": self._effort_for(request.tier),
                "format": {"type": "json_schema", "schema": request.schema},
            },
        }
        use_fallback = self.settings.anthropic_server_fallbacks and model in FALLBACK_MODELS
        started = time.perf_counter()
        try:
            if use_fallback:
                resp = self.client.beta.messages.create(**kwargs, betas=[FALLBACK_BETA], fallbacks="default")
            else:
                resp = self.client.messages.create(**kwargs)
        except anthropic.AuthenticationError as exc:
            raise LLMUnavailableError(
                "Anthropic rejected the credentials.",
                hint="Run `ant auth login`, or set ANTHROPIC_API_KEY (CI/servers: a key in the secret store).",
            ) from exc
        except anthropic.PermissionDeniedError as exc:
            raise LLMUnavailableError(f"Anthropic denied access to {model}: {exc.message}") from exc
        except anthropic.NotFoundError as exc:
            raise LLMError(f"Model {model} was not found: {exc.message}") from exc
        except anthropic.RateLimitError as exc:
            raise LLMUnavailableError("Anthropic rate limit hit (after SDK retries).") from exc
        except anthropic.BadRequestError as exc:
            raise LLMError(f"Anthropic rejected the request: {exc.message}") from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code >= 500:
                raise LLMUnavailableError(f"Anthropic server error {exc.status_code}.") from exc
            raise LLMError(f"Anthropic error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMUnavailableError(
                "Cannot reach the Anthropic API.", hint="Check network/proxy, or use DOCINTEL_LLM_PROVIDER=ollama."
            ) from exc

        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            raise LLMRefusalError(f"{model} declined the request (category: {category}).")
        if resp.stop_reason == "max_tokens":
            raise LLMOutputError(
                f"{model} hit max_tokens before finishing.", hint="Raise DOCINTEL_ANTHROPIC_MAX_TOKENS."
            )
        text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
        if text is None:
            raise LLMOutputError(f"{model} returned no text block.")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMOutputError(f"{model} returned invalid JSON: {text[:200]!r}") from exc

        served_by = getattr(resp, "model", model) or model
        usage = resp.usage
        return LLMResponse(
            data=data,
            provider=self.name,
            model=served_by,
            tier=request.tier,
            latency_s=round(time.perf_counter() - started, 3),
            input_tokens=int(usage.input_tokens or 0)
            + int(getattr(usage, "cache_read_input_tokens", 0) or 0)
            + int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
            output_tokens=int(usage.output_tokens or 0),
            cost_usd=estimate_cost(served_by, usage),
            raw_text=text,
            meta={
                "request_id": getattr(resp, "_request_id", None),
                "cache_read_tokens": getattr(usage, "cache_read_input_tokens", 0),
                "fallback_enabled": use_fallback,
            },
        )

    def health(self) -> dict:
        """No network call (a probe must not spend tokens). Reports credential presence."""
        import os

        has_key = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
        return {
            "provider": self.name,
            "ok": True,
            "models": [self.settings.anthropic_fast_model, self.settings.anthropic_strong_model],
            "credential_source": "env" if has_key else "sdk default chain (ant auth login profile)",
        }
