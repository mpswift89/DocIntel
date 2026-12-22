from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from ..settings import Settings, get_settings
from .base import BaseLLMProvider, BaseLLMRouter, LLMAttempt, LLMRequest, LLMResponse, ProviderError
from .providers import OllamaProvider, RulesProvider, VertexGeminiProvider


@dataclass(frozen=True)
class Link:
    provider: str
    model: str
    min_confidence: float | None = None  # cascade gate: escalate when output confidence is below


R = Link("rules", "rules-v1")


def _profiles(s: Settings) -> dict[str, dict[str, list[Link]]]:
    om, fast, pro = s.ollama_model, s.vertex_model_fast, s.vertex_model_pro
    return {
        # Zero cost, deterministic. Default locally and for CI evals.
        "local-rules": {"*": [R]},
        # Cascade: rules first, escalate to the local model only when rules are unsure.
        "local-ollama": {
            "extract_invoice": [Link("rules", "rules-v1", 0.8), Link("ollama", om), R],
            "classify_item": [Link("rules", "rules-v1", 0.7), Link("ollama", om), R],
            "draft_notification": [Link("ollama", om), R],
            "*": [R],
        },
        # Benchmark profile: always ask the local model first.
        "local-ollama-first": {"*": [Link("ollama", om), R]},
        # GCP: rules -> Gemini Flash -> Gemini Pro.
        "gcp-vertex": {
            "extract_invoice": [Link("rules", "rules-v1", 0.8), Link("vertex", fast, 0.6), Link("vertex", pro), R],
            "classify_item": [Link("rules", "rules-v1", 0.7), Link("vertex", fast), R],
            "draft_notification": [Link("vertex", fast), R],
            "triage_summary": [Link("vertex", fast), R],
            "*": [R],
        },
    }


PROFILES = ("local-rules", "local-ollama", "local-ollama-first", "gcp-vertex")


def validate(req: LLMRequest, data: dict[str, Any] | None) -> str | None:
    """Return an error string when the output is unusable for the task."""
    if data is None:
        return "no structured output"
    if req.task == "extract_invoice":
        if not isinstance(data.get("lines", []), list):
            return "lines must be a list"
        if data.get("subtotal") is None and data.get("total") is None and not data.get("lines"):
            return "no amounts extracted"
    elif req.task == "classify_item":
        allowed = set(req.context.get("allowed_categories") or [])
        if allowed and data.get("category") not in allowed:
            return f"category {data.get('category')!r} not in candidate set"
    elif req.task in ("draft_notification", "triage_summary"):
        if not (data.get("text") or "").strip():
            return "empty text"
    return None


class ProfileRouter(BaseLLMRouter):
    def __init__(self, profile: str, providers: dict[str, BaseLLMProvider], table: dict[str, list[Link]]):
        self.profile = profile
        self.providers = providers
        self.table = table

    def chain(self, task: str) -> list[Link]:
        return [link for link in self.table.get(task, self.table.get("*", [R])) if link.provider in self.providers]

    async def route(self, req: LLMRequest) -> LLMResponse:
        attempts: list[LLMAttempt] = []
        gated: LLMResponse | None = None  # valid but below a confidence gate
        invalid: LLMResponse | None = None  # produced output that failed task validation
        chain = self.chain(req.task)
        for i, link in enumerate(chain):
            provider = self.providers[link.provider]
            t0 = time.perf_counter()
            soft = False
            try:
                resp = await provider.generate(req, link.model)
                error = validate(req, resp.data if (req.json_schema or link.provider == "rules") else {"text": resp.text})
                soft = error is not None
            except (ProviderError, ValueError, KeyError, TimeoutError) as exc:
                resp, error = None, f"{type(exc).__name__}: {exc}"
            latency = round((time.perf_counter() - t0) * 1000, 2)
            if resp is not None and error is None and link.min_confidence is not None:
                conf = float((resp.data or {}).get("confidence", 0.0))
                if conf < link.min_confidence and i < len(chain) - 1:
                    error = f"confidence {conf:.2f} below gate {link.min_confidence}"
                    gated = gated or resp
            if soft and resp is not None:
                invalid = resp
            attempts.append(
                LLMAttempt(
                    provider=link.provider,
                    model=link.model,
                    ok=error is None,
                    latency_ms=latency,
                    tokens_in=resp.tokens_in if resp else 0,
                    tokens_out=resp.tokens_out if resp else 0,
                    cost_usd=resp.cost_usd if resp else 0.0,
                    error=error,
                )
            )
            if resp is not None and error is None:
                return self._finish(resp, attempts, fallback=i > 0)
        # chain exhausted: best effort = a valid low-confidence answer, else the last model output that the
        # caller can still inspect (e.g. "no amounts extracted" -> the agent holds the package as unreadable)
        best = gated or invalid
        if best is not None:
            return self._finish(best, attempts, fallback=True)
        raise ProviderError(f"all providers failed for task {req.task}: {[a.error for a in attempts]}")

    @staticmethod
    def _finish(resp: LLMResponse, attempts: list[LLMAttempt], fallback: bool) -> LLMResponse:
        resp.attempts = attempts
        resp.fallback_used = fallback
        resp.cost_usd = round(sum(a.cost_usd for a in attempts), 6)
        resp.latency_ms = round(sum(a.latency_ms for a in attempts), 2)
        return resp

    def describe(self) -> dict[str, Any]:
        tasks = sorted(set(self.table) - {"*"}) + ["*"]
        return {
            "profile": self.profile,
            "providers": sorted(self.providers),
            "routes": {t: [f"{link.provider}:{link.model}" + (f"@{link.min_confidence}" if link.min_confidence else "") for link in self.chain(t)] for t in tasks},
        }


def build_llm_router(settings: Settings | None = None, profile: str | None = None) -> ProfileRouter:
    settings = settings or get_settings()
    name = profile or settings.llm_profile_name
    table = _profiles(settings).get(name)
    if table is None:
        raise ValueError(f"unknown LLM_PROFILE {name!r}; choose one of {PROFILES}")
    needed = {link.provider for links in table.values() for link in links}
    providers: dict[str, BaseLLMProvider] = {"rules": RulesProvider()}
    if "ollama" in needed:
        providers["ollama"] = OllamaProvider(settings.ollama_url, settings.llm_timeout_s)
    if "vertex" in needed:
        providers["vertex"] = VertexGeminiProvider(settings.gcp_project, settings.gcp_region)
    return ProfileRouter(name, providers, table)
