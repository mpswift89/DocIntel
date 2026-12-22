"""BaseLLMRouter: task-aware multi-model routing with validation-driven fallback.

Providers
* rules   - deterministic, zero-cost task implementations (regex invoice parser, retrieval-ranked
            classification, Spanish templates). Always the last link of every chain.
* ollama  - any local Ollama model (Apple Silicon friendly), JSON-schema constrained output.
* vertex  - Gemini on Vertex AI (google-genai SDK), used when APP_ENV=gcp.

Profiles (LLM_PROFILE) map each task to an ordered chain of (provider, model). The router tries each
link; a link fails over on transport errors, timeouts or output that does not validate against the
task's JSON schema. Every attempt is reported (provider, model, tokens, cost, latency, fallback) so
trajectories and evals can compare routing profiles.
"""

from __future__ import annotations

from .base import BaseLLMProvider, BaseLLMRouter, LLMAttempt, LLMRequest, LLMResponse
from .router import PROFILES, ProfileRouter, build_llm_router

__all__ = [
    "PROFILES",
    "BaseLLMProvider",
    "BaseLLMRouter",
    "LLMAttempt",
    "LLMRequest",
    "LLMResponse",
    "ProfileRouter",
    "build_llm_router",
]
