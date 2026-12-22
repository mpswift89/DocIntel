"""One small interface over three model backends: mock, ollama, openai_compat.

Role: hide wire formats, and make timeouts, retries, token usage, latency and cost visible to the rest of the app.
Production failure mode: retrying everything. A 400 never succeeds on retry, and synchronized retries after a 429
    keep an overloaded server down. Retry only transient errors, with backoff and jitter.
Interview talking point: "Time to first token depends on prompt length (prefill), total time on output length
    (decode). So I shorten prompts for TTFT and answers for total latency."
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Iterator
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from app.config import Settings, environment
from app.llm.decoding import DecodingParams
from app.observability import log
from app.text import count_tokens


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class LLMRequest(BaseModel):
    messages: list[Message]
    params: DecodingParams
    json_schema: dict[str, Any] | None = None


class LLMResponse(BaseModel):
    text: str
    finish_reason: str  # "stop", or "length" when max_tokens cut the reply
    prompt_tokens: int
    completion_tokens: int
    usage_source: Literal["provider", "estimate"]
    latency_ms: float
    ttft_ms: float | None = None
    cost_usd: float | None = None
    retries: int = 0
    provider: str
    model: str
    simulated: bool = False  # True for the mock: latency is computed, not measured


class LLMError(RuntimeError):
    def __init__(self, message: str, retryable: bool, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after_s = retry_after_s


# A stream yields text deltas and ends with exactly one LLMResponse.
StreamItem = str | LLMResponse


class Provider:
    name: str = "base"

    def __init__(self, settings: Settings, sleep: Callable[[float], None] = time.sleep) -> None:
        self.settings = settings
        self.cfg = settings.llm
        self._sleep = sleep

    # --- implemented by each backend ---
    def _stream_once(self, request: LLMRequest) -> Iterator[StreamItem]:
        raise NotImplementedError

    def _complete_once(self, request: LLMRequest) -> LLMResponse:
        raise NotImplementedError

    # --- shared behaviour ---
    def complete(self, request: LLMRequest) -> LLMResponse:
        for attempt in range(self.cfg.max_retries + 1):
            try:
                response = self._complete_once(request)
                return response.model_copy(update={"retries": attempt})
            except LLMError as exc:
                self._wait_or_raise(exc, attempt)
        raise AssertionError("unreachable")

    def stream(self, request: LLMRequest) -> Iterator[StreamItem]:
        for attempt in range(self.cfg.max_retries + 1):
            started = False
            try:
                for item in self._stream_once(request):
                    started = True
                    yield (
                        item.model_copy(update={"retries": attempt})
                        if isinstance(item, LLMResponse)
                        else item
                    )
                return
            except LLMError as exc:
                # The client has already seen part of this answer: a retry would repeat or contradict it.
                if started:
                    raise
                self._wait_or_raise(exc, attempt)

    def _wait_or_raise(self, exc: LLMError, attempt: int) -> None:
        # TRY CHANGING: ignore `exc.retryable`. A wrong API key (401) now waits through every backoff before failing.
        if not exc.retryable or attempt >= self.cfg.max_retries:
            raise exc
        # Exponential backoff with full jitter: 0..0.5s, 0..1s, 0..2s, ... unless the server says how long to wait.
        # TRY CHANGING: replace random.uniform(0, cap) with cap. Clients that failed together then retry together.
        cap = self.cfg.backoff_base_s * 2**attempt
        delay = exc.retry_after_s if exc.retry_after_s is not None else random.uniform(0, cap)
        log.warning("llm_retry", attempt=attempt + 1, delay_s=round(delay, 2), error=str(exc)[:200])
        self._sleep(min(delay, 30))

    def _cost(self, prompt_tokens: int, completion_tokens: int) -> float | None:
        price = self.cfg.pricing.get(self.cfg.provider)
        if price is None or price.input_per_1m is None or price.output_per_1m is None:
            return None
        return (prompt_tokens * price.input_per_1m + completion_tokens * price.output_per_1m) / 1_000_000

    def _response(
        self,
        request: LLMRequest,
        text: str,
        finish_reason: str,
        started_at: float,
        ttft_ms: float | None,
        prompt_tokens: int | None,
        completion_tokens: int | None,
    ) -> LLMResponse:
        reported = prompt_tokens is not None and completion_tokens is not None
        prompt = (
            prompt_tokens
            if prompt_tokens is not None
            else sum(count_tokens(m.content) for m in request.messages)
        )
        completion = completion_tokens if completion_tokens is not None else count_tokens(text)
        return LLMResponse(
            text=text,
            finish_reason=finish_reason,
            prompt_tokens=prompt,
            completion_tokens=completion,
            usage_source="provider" if reported else "estimate",
            latency_ms=round((time.perf_counter() - started_at) * 1000, 2),
            ttft_ms=ttft_ms,
            cost_usd=self._cost(prompt, completion),
            provider=self.name,
            model=self.cfg.model,
        )


class HttpProvider(Provider):
    """Shared HTTP plumbing: error classification and line streaming."""

    path = ""
    default_base_url = ""

    def __init__(
        self,
        settings: Settings,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(settings, sleep)
        # TRY CHANGING: llm.timeout_s to 0.5 with a real model: every call times out, is retried and fails with a 503.
        self._client = httpx.Client(
            base_url=(self.cfg.base_url or self.default_base_url).rstrip("/"),
            timeout=httpx.Timeout(self.cfg.timeout_s, connect=5),
            headers=self._headers(),
            transport=transport,
        )

    def _headers(self) -> dict[str, str]:
        return {}

    def _payload(self, request: LLMRequest, stream: bool) -> dict[str, Any]:
        raise NotImplementedError

    def _post(self, request: LLMRequest) -> dict[str, Any]:
        try:
            response = self._client.post(self.path, json=self._payload(request, stream=False))
            self._raise_for_status(response)
            body = response.json()
        except httpx.TimeoutException as exc:
            raise LLMError(f"{self.name} timed out after {self.cfg.timeout_s}s", retryable=True) from exc
        except httpx.TransportError as exc:
            raise LLMError(
                f"cannot reach {self.name} at {self._client.base_url}: {exc}", retryable=True
            ) from exc
        except json.JSONDecodeError as exc:
            raise LLMError(f"{self.name} returned a body that is not JSON", retryable=True) from exc
        if not isinstance(body, dict):
            raise LLMError(f"{self.name} returned an unexpected body", retryable=False)
        return body

    def _lines(self, request: LLMRequest) -> Iterator[str]:
        try:
            with self._client.stream("POST", self.path, json=self._payload(request, stream=True)) as response:
                if response.status_code >= 400:
                    response.read()
                self._raise_for_status(response)
                yield from (line for line in response.iter_lines() if line.strip())
        except httpx.TimeoutException as exc:
            raise LLMError(f"{self.name} timed out after {self.cfg.timeout_s}s", retryable=True) from exc
        except httpx.TransportError as exc:
            raise LLMError(
                f"cannot reach {self.name} at {self._client.base_url}: {exc}", retryable=True
            ) from exc

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        retry_after = response.headers.get("retry-after", "")
        raise LLMError(
            f"{self.name} returned HTTP {response.status_code}: {response.text[:300]}",
            retryable=response.status_code in {408, 409, 429} or response.status_code >= 500,
            retry_after_s=float(retry_after) if retry_after.replace(".", "", 1).isdigit() else None,
        )


class OllamaProvider(HttpProvider):
    """Ollama's native API. Its OpenAI-compatible endpoint has no way to set num_ctx, so long prompts get truncated."""

    name = "ollama"
    path = "/api/chat"
    default_base_url = "http://localhost:11434"

    def _payload(self, request: LLMRequest, stream: bool) -> dict[str, Any]:
        params = request.params
        payload: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": [m.model_dump() for m in request.messages],
            "stream": stream,
            "think": False,  # reasoning tokens would count against max_tokens and delay the first visible token
            "options": {
                "temperature": params.temperature,
                "top_p": params.top_p,
                "num_predict": params.max_tokens,
                "num_ctx": self.cfg.context_window,
                "stop": params.stop,
            },
        }
        if request.json_schema and self.cfg.json_mode:
            # Constrained decoding: tokens that would break the schema get probability zero.
            payload["format"] = request.json_schema
        return payload

    def _complete_once(self, request: LLMRequest) -> LLMResponse:
        started = time.perf_counter()
        body = self._post(request)
        text = body.get("message", {}).get("content", "")
        return self._response(
            request, text, body.get("done_reason") or "stop", started, None,
            body.get("prompt_eval_count"), body.get("eval_count"),
        )  # fmt: skip

    def _stream_once(self, request: LLMRequest) -> Iterator[StreamItem]:
        started, ttft, parts = time.perf_counter(), None, []
        for line in self._lines(request):  # one JSON object per line
            event = _json_line(line, self.name)
            if event.get("error"):
                raise LLMError(f"ollama: {event['error']}", retryable=False)
            delta = event.get("message", {}).get("content", "")
            if delta:
                ttft = ttft or _elapsed_ms(started)
                parts.append(delta)
                yield delta
            if event.get("done"):
                yield self._response(
                    request, "".join(parts), event.get("done_reason") or "stop", started, ttft,
                    event.get("prompt_eval_count"), event.get("eval_count"),
                )  # fmt: skip
                return
        raise LLMError("ollama closed the stream before it was done", retryable=True)


class OpenAICompatProvider(HttpProvider):
    """POST {base_url}/chat/completions, the format spoken by OpenAI, vLLM, Together, Groq, LM Studio and others."""

    name = "openai_compat"
    path = "/chat/completions"
    default_base_url = "https://api.openai.com/v1"

    def _headers(self) -> dict[str, str]:
        key = environment().get("LLM_API_KEY", "")
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _payload(self, request: LLMRequest, stream: bool) -> dict[str, Any]:
        params = request.params
        payload: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": [m.model_dump() for m in request.messages],
            "temperature": params.temperature,
            "top_p": params.top_p,
            # Some hosted reasoning models only accept max_completion_tokens and a fixed temperature: adjust here.
            "max_tokens": params.max_tokens,
            "stream": stream,
        }
        if params.stop:
            payload["stop"] = params.stop
        if stream:
            payload["stream_options"] = {"include_usage": True}
        if request.json_schema and self.cfg.json_mode:
            # json_object is the most widely supported option. It guarantees JSON syntax, not our schema, which is one
            # reason the validate-and-repair loop still exists.
            payload["response_format"] = {"type": "json_object"}
        return payload

    def _complete_once(self, request: LLMRequest) -> LLMResponse:
        started = time.perf_counter()
        body = self._post(request)
        try:
            choice = body["choices"][0]
            text = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("openai_compat reply has no choices[0].message.content", retryable=False) from exc
        usage = body.get("usage") or {}
        return self._response(
            request, text, choice.get("finish_reason") or "stop", started, None,
            usage.get("prompt_tokens"), usage.get("completion_tokens"),
        )  # fmt: skip

    def _stream_once(self, request: LLMRequest) -> Iterator[StreamItem]:
        started, ttft, parts = time.perf_counter(), None, []
        finish: str | None = None
        done = False
        usage: dict[str, Any] = {}
        for line in self._lines(request):  # Server-Sent Events: "data: {...}" lines, then "data: [DONE]"
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                done = True
                break
            event = _json_line(data, self.name)
            usage = event.get("usage") or usage
            for choice in event.get("choices") or []:
                delta = (choice.get("delta") or {}).get("content") or ""
                finish = choice.get("finish_reason") or finish
                if delta:
                    ttft = ttft or _elapsed_ms(started)
                    parts.append(delta)
                    yield delta
        if not done and finish is None:
            raise LLMError("openai_compat closed the stream before it was done", retryable=True)
        yield self._response(
            request, "".join(parts), finish or "stop", started, ttft,
            usage.get("prompt_tokens"), usage.get("completion_tokens"),
        )  # fmt: skip


class MockProvider(Provider):
    """Offline and deterministic. The behaviour lives in mock_model.py; this class only does the accounting."""

    name = "mock"

    def _complete_once(self, request: LLMRequest) -> LLMResponse:
        from app.llm.mock_model import generate

        text, finish = generate(request, self.settings.mock)
        prompt = sum(count_tokens(m.content) for m in request.messages)
        completion = count_tokens(text)
        # TRY CHANGING: double mock.decode_ms_per_token, then prefill_ms_per_1k_tokens. Decode dominates total latency,
        # which is why "answer in two sentences" is often the cheapest latency fix.
        prefill = prompt / 1000 * self.settings.mock.prefill_ms_per_1k_tokens
        decode = completion * self.settings.mock.decode_ms_per_token
        return LLMResponse(
            text=text, finish_reason=finish, prompt_tokens=prompt, completion_tokens=completion,
            usage_source="estimate", latency_ms=round(prefill + decode, 2), ttft_ms=round(prefill, 2),
            cost_usd=self._cost(prompt, completion), provider=self.name, model=self.cfg.model, simulated=True,
        )  # fmt: skip

    def _stream_once(self, request: LLMRequest) -> Iterator[StreamItem]:
        response = self._complete_once(request)
        for start in range(0, len(response.text), 12):
            self._sleep(3 * self.settings.mock.decode_ms_per_token / 1000)  # 12 characters ≈ 3 tokens
            yield response.text[start : start + 12]
        yield response


PROVIDERS: dict[str, type[Provider]] = {
    "mock": MockProvider,
    "ollama": OllamaProvider,
    "openai_compat": OpenAICompatProvider,
}


def make_provider(settings: Settings) -> Provider:
    return PROVIDERS[settings.llm.provider](settings)


def _json_line(line: str, name: str) -> dict[str, Any]:
    try:
        event = json.loads(line)
    except json.JSONDecodeError as exc:
        raise LLMError(f"{name} sent a stream line that is not JSON", retryable=True) from exc
    return event if isinstance(event, dict) else {}


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)
