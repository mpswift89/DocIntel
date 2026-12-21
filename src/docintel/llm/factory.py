"""Provider selection: the one switch is DOCINTEL_LLM_PROVIDER."""

from __future__ import annotations

from docintel.config import Settings
from docintel.llm.base import LLMProvider


def create_provider(settings: Settings) -> LLMProvider:
    name = settings.llm_provider
    if name == "ollama":
        from docintel.llm.ollama import OllamaProvider

        return OllamaProvider(settings)
    if name == "anthropic":
        from docintel.llm.anthropic import AnthropicProvider

        return AnthropicProvider(settings)
    if name == "rules":
        from docintel.llm.rules import RulesProvider

        return RulesProvider(settings)
    raise ValueError(f"Unknown DOCINTEL_LLM_PROVIDER={name!r} (expected ollama, anthropic or rules)")
