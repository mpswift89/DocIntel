"""The provider interface: one method, JSON in a schema, two tiers.

Providers know nothing about invoices. They take a system prompt, a user prompt and
a JSON schema, and return parsed JSON plus usage. Prompts, schema, grounding and
verification live in the pipeline, so adding a provider is about 80 lines (see
docs/TUTORIAL.md, "Add an LLM provider").
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum

from docintel.models import DocumentText


class Tier(StrEnum):
    FAST = "fast"  # first pass: cheap and quick
    STRONG = "strong"  # escalation: more capable, slower and/or pricier


@dataclass
class LLMRequest:
    system: str
    user: str
    schema: dict
    tier: Tier
    # The structured document. JSON-only providers ignore it; the rules baseline
    # reads lines from it, and a vision provider could render page images from it.
    document: DocumentText | None = None
    # Upper limit for a local model, thinking included. Providers with their own limit ignore it.
    max_output_tokens: int | None = None


@dataclass
class LLMResponse:
    data: dict
    provider: str
    model: str
    tier: Tier
    latency_s: float
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    raw_text: str = ""
    meta: dict = field(default_factory=dict)


class LLMProvider(ABC):
    name: str = "abstract"
    #: False when both tiers are the same thing (escalating would repeat the call).
    supports_escalation: bool = True
    #: True when the model answers in the short wire format (extract/compact.py).
    compact_output: bool = False

    @abstractmethod
    def model_for(self, tier: Tier) -> str: ...

    @abstractmethod
    def complete_json(self, request: LLMRequest) -> LLMResponse: ...

    def health(self) -> dict:
        """Cheap readiness probe. Must not spend tokens."""
        return {"provider": self.name, "ok": True}

    def close(self) -> None:  # noqa: B027 - optional hook, default no-op
        pass
