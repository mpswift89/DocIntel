"""Local LLM through Ollama's native /api/chat (offline, zero API spend).

The native endpoint is used, not the OpenAI-compatible /v1 one that Qwen Code uses,
because only the native API takes all three of the following:
  * ``format``: a full JSON schema. Decoding is grammar-constrained, so the reply
    always parses.
  * ``think``: per-request thinking on/off or level (qwen4: low...max).
  * ``options.num_ctx``: kept equal to Qwen Code's contextWindowSize. A different value
    would make Ollama reload the 35 GB model each time the two tools alternate.
"""

from __future__ import annotations

import json
import time

import httpx

from docintel.config import Settings
from docintel.errors import LLMError, LLMOutputError, LLMUnavailableError
from docintel.llm.base import LLMProvider, LLMRequest, LLMResponse, Tier


def _think_value(level: str) -> bool | str:
    if level == "false":
        return False
    if level == "true":
        return True
    return level


def _same_model(configured: str, installed: str) -> bool:
    if ":" not in configured:
        configured += ":latest"
    return configured == installed


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.settings = settings
        self.client = client or httpx.Client(
            base_url=settings.ollama_base_url,
            timeout=httpx.Timeout(settings.ollama_timeout_s, connect=5.0),
        )
        self.compact_output = settings.ollama_compact
        # Escalation is meaningful when the tiers differ in model or thinking level.
        self.supports_escalation = (settings.ollama_fast_model, settings.ollama_fast_think) != (
            settings.ollama_strong_model,
            settings.ollama_strong_think,
        )

    def model_for(self, tier: Tier) -> str:
        s = self.settings
        return s.ollama_fast_model if tier is Tier.FAST else s.ollama_strong_model

    def _think_for(self, tier: Tier) -> bool | str:
        s = self.settings
        return _think_value(s.ollama_fast_think if tier is Tier.FAST else s.ollama_strong_think)

    def _post(self, body: dict) -> httpx.Response:
        try:
            return self.client.post("/api/chat", json=body)
        except httpx.ConnectError as exc:
            raise LLMUnavailableError(
                f"Cannot reach Ollama at {self.settings.ollama_base_url}.",
                hint="Start it with `ollama serve` (or open the Ollama app).",
            ) from exc
        except httpx.TimeoutException as exc:
            raise LLMUnavailableError(
                f"Ollama did not answer within {self.settings.ollama_timeout_s:.0f}s.",
                hint="Raise DOCINTEL_OLLAMA_TIMEOUT_S, lower the thinking level, or use a smaller model.",
            ) from exc

    def complete_json(self, request: LLMRequest) -> LLMResponse:
        model = self.model_for(request.tier)
        body: dict = {
            "model": model,
            "stream": False,
            "format": request.schema,
            "think": self._think_for(request.tier),
            "keep_alive": self.settings.ollama_keep_alive,
            "options": {"temperature": 0, "seed": 7, "num_ctx": self.settings.ollama_num_ctx},
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
        }
        if request.max_output_tokens:
            body["options"]["num_predict"] = request.max_output_tokens
        started = time.perf_counter()
        resp = self._post(body)
        if resp.status_code == 400 and "does not support thinking" in resp.text:
            body.pop("think")  # a non-thinking model: retry without the flag
            resp = self._post(body)
        if resp.status_code == 404:
            raise LLMUnavailableError(f"Model '{model}' is not installed in Ollama.", hint=f"ollama pull {model}")
        if resp.status_code >= 500:
            raise LLMUnavailableError(f"Ollama error HTTP {resp.status_code}: {resp.text[:300]}")
        if resp.status_code >= 400:
            raise LLMError(f"Ollama rejected the request (HTTP {resp.status_code}): {resp.text[:300]}")
        payload = resp.json()
        content = (payload.get("message") or {}).get("content") or ""
        if payload.get("done_reason") == "length":
            raise LLMOutputError("Ollama stopped at the length limit before finishing the JSON.")
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise LLMOutputError(f"Ollama returned invalid JSON: {content[:200]!r}") from exc
        if not isinstance(data, dict):
            raise LLMOutputError("Ollama returned JSON that is not an object.")
        return LLMResponse(
            data=data,
            provider=self.name,
            model=model,
            tier=request.tier,
            latency_s=round(time.perf_counter() - started, 3),
            input_tokens=int(payload.get("prompt_eval_count") or 0),
            output_tokens=int(payload.get("eval_count") or 0),
            cost_usd=0.0,
            raw_text=content,
            meta={"think": body.get("think"), "load_s": round((payload.get("load_duration") or 0) / 1e9, 2)},
        )

    def health(self) -> dict:
        try:
            r = self.client.get("/api/tags", timeout=3.0)
            r.raise_for_status()
            installed = [m.get("name", "") for m in r.json().get("models", [])]
        except (httpx.HTTPError, ValueError) as exc:
            return {"provider": self.name, "ok": False, "error": f"Ollama unreachable: {exc}"}
        wanted = {self.settings.ollama_fast_model, self.settings.ollama_strong_model}
        missing = sorted(m for m in wanted if not any(_same_model(m, i) for i in installed))
        return {
            "provider": self.name,
            "ok": not missing,
            "models": sorted(wanted),
            "missing": missing,
            **({"error": f"run: ollama pull {' '.join(missing)}"} if missing else {}),
        }

    def close(self) -> None:
        self.client.close()
