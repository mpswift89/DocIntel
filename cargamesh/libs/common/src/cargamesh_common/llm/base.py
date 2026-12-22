from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field


class LLMRequest(BaseModel):
    task: str  # extract_invoice | classify_item | draft_notification | triage_summary
    system: str = ""
    prompt: str
    json_schema: dict[str, Any] | None = None
    context: dict[str, Any] = Field(default_factory=dict)  # structured inputs for the rules provider
    temperature: float = 0.0
    max_tokens: int = 1024


class LLMAttempt(BaseModel):
    provider: str
    model: str
    ok: bool
    latency_ms: float
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    error: str | None = None


class LLMResponse(BaseModel):
    task: str
    text: str = ""
    data: dict[str, Any] | None = None
    provider: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    fallback_used: bool = False
    attempts: list[LLMAttempt] = Field(default_factory=list)


class ProviderError(Exception):
    pass


class BaseLLMProvider(ABC):
    name: str

    @abstractmethod
    async def generate(self, req: LLMRequest, model: str) -> LLMResponse: ...

    def supports(self, task: str) -> bool:
        return True


class BaseLLMRouter(ABC):
    @abstractmethod
    async def route(self, req: LLMRequest) -> LLMResponse: ...

    @abstractmethod
    def describe(self) -> dict[str, Any]: ...
