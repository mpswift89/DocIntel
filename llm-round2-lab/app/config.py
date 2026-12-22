"""Typed settings: configs/default.yaml -> Pydantic models -> environment overrides.

Role: one validated object describes every knob, so an eval report can store the exact config that produced it.
Production failure mode: a misspelled key is silently ignored and the team "tests" a setting that never applied.
    `extra="forbid"` turns that into a startup error.
Interview talking point: "Every eval run snapshots its config; without that, a metric change can't be attributed."
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parent.parent

ChunkerName = Literal["fixed_size", "recursive_sentence", "markdown_header"]
RetrieverMode = Literal["vector_only", "bm25_only", "hybrid_rrf"]
ProviderName = Literal["mock", "ollama", "openai_compat"]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppCfg(Section):
    as_of_date: date
    log_level: str = "INFO"
    docs_dir: str
    extra_docs_dirs: list[str] = []
    index_dir: str
    db_path: str
    reports_dir: str
    finetuning_dir: str


class ApiCfg(Section):
    cors_origins: list[str]
    rate_limit_per_minute: int = Field(ge=1)
    max_query_chars: int = Field(ge=1)


class Price(Section):
    input_per_1m: float | None
    output_per_1m: float | None


class LlmCfg(Section):
    provider: ProviderName
    model: str
    base_url: str = ""
    timeout_s: float = Field(gt=0)
    max_retries: int = Field(ge=0)
    backoff_base_s: float = Field(ge=0)
    context_window: int = Field(ge=256)
    budget_policy: Literal["truncate", "compact", "error"]
    json_mode: bool
    pricing: dict[ProviderName, Price]


class MockCfg(Section):
    malformed_rate: float = Field(ge=0, le=1)
    prefill_ms_per_1k_tokens: float = Field(ge=0)
    decode_ms_per_token: float = Field(ge=0)


class DecodingCfg(Section):
    temperature: float = Field(ge=0, le=2)
    top_p: float = Field(gt=0, le=1)
    max_tokens: int = Field(ge=1)
    stop: list[str] = []


class StructuredCfg(Section):
    repair_enabled: bool
    max_repairs: int = Field(ge=0, le=5)


class RouterCfg(Section):
    mode: Literal["rules", "llm", "hybrid"]
    min_confidence: float = Field(ge=0, le=1)
    fallback_route: Literal["clarify", "rag_policy", "refuse"]


class PromptCfg(Section):
    template: str
    max_history_turns: int = Field(ge=0)


class GuardrailCfg(Section):
    block_injection: bool
    redact_pii: bool
    check_grounding: bool
    min_claim_support: float = Field(ge=0, le=1)


class EmbeddingCfg(Section):
    backend: Literal["hash", "sentence_transformers", "auto"]
    dim: int = Field(ge=16)
    model: str


class Bm25Cfg(Section):
    k1: float = Field(ge=0)
    b: float = Field(ge=0, le=1)


class RetrieverCfg(Section):
    mode: RetrieverMode
    top_k: int = Field(ge=1, le=50)
    fetch_k: int = Field(ge=1, le=200)
    rrf_k: int = Field(ge=0)
    alpha: float = Field(ge=0, le=1)
    min_score: float = Field(ge=0, le=1)
    only_current: bool


class RerankerCfg(Section):
    enabled: bool
    kind: Literal["lexical", "cross_encoder"]
    model: str
    min_score: float = Field(ge=0, le=1)


class StoreCfg(Section):
    kind: Literal["files", "qdrant"]
    url: str = ""
    collection: str = Field(pattern=r"^[A-Za-z0-9_-]+$")


class RewriteCfg(Section):
    enabled: bool
    min_strength: float = Field(ge=0, le=1)
    max_rewrites: int = Field(ge=0, le=3)


class RagCfg(Section):
    chunker: ChunkerName
    chunk_size: int = Field(ge=5, le=5000)
    chunk_overlap: int = Field(ge=0)
    embedding: EmbeddingCfg
    store: StoreCfg
    bm25: Bm25Cfg
    retriever: RetrieverCfg
    reranker: RerankerCfg
    rewrite: RewriteCfg

    @model_validator(mode="after")
    def _overlap_smaller_than_chunk(self) -> RagCfg:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError(
                f"chunk_overlap ({self.chunk_overlap}) must be smaller than chunk_size ({self.chunk_size}); "
                "otherwise the window never advances"
            )
        return self


class EvalCfg(Section):
    dataset: str
    judge: Literal["auto", "rules", "llm"]


class Settings(Section):
    app: AppCfg
    api: ApiCfg
    llm: LlmCfg
    mock: MockCfg
    decoding: DecodingCfg
    structured: StructuredCfg
    router: RouterCfg
    prompt: PromptCfg
    guardrails: GuardrailCfg
    rag: RagCfg
    eval: EvalCfg

    def path(self, relative: str) -> Path:
        """Resolve a configured path against the repo root (absolute paths pass through)."""
        return ROOT / relative

    def with_overrides(self, overrides: dict[str, Any]) -> Settings:
        """Return a re-validated copy, e.g. {"rag.retriever.mode": "bm25_only"}."""
        data = self.model_dump()
        for dotted, value in overrides.items():
            _set_dotted(data, dotted, value)
        return Settings.model_validate(data)


# Secrets are deliberately absent: LLM_API_KEY is read by the provider and never stored in Settings,
# because Settings is written into every eval report.
ENV_OVERRIDES = {
    "LLM_PROVIDER": "llm.provider",
    "LLM_MODEL": "llm.model",
    "LLM_BASE_URL": "llm.base_url",
    "LLM_CONTEXT_WINDOW": "llm.context_window",
    "EMBEDDING_BACKEND": "rag.embedding.backend",
    "QDRANT_URL": "rag.store.url",
    "LOG_LEVEL": "app.log_level",
}


def _set_dotted(data: dict[str, Any], dotted: str, value: Any) -> None:
    *parents, leaf = dotted.split(".")
    node = data
    for key in parents:
        if not isinstance(node.get(key), dict):
            raise KeyError(f"unknown config key: {dotted}")
        node = node[key]
    if leaf not in node:
        raise KeyError(f"unknown config key: {dotted}")
    node[leaf] = value


def environment() -> dict[str, str]:
    """Process environment on top of .env (the real environment wins)."""
    from_file = {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None}
    return {**from_file, **os.environ}


def _read_yaml(path: Path) -> dict[str, Any]:
    """Read a config file. `extends: default.yaml` starts from another file and changes only the keys listed."""
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    parent = data.pop("extends", None)
    return _merge(_read_yaml(path.parent / parent), data) if parent else data


def _merge(base: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in changes.items():
        both = isinstance(value, dict) and isinstance(base.get(key), dict)
        merged[key] = _merge(base[key], value) if both else value
    return merged


def load_settings(path: str | Path | None = None, use_env: bool = True) -> Settings:
    env = environment() if use_env else {}
    data = _read_yaml(ROOT / (path or env.get("LAB_CONFIG") or "configs/default.yaml"))
    for env_name, dotted in ENV_OVERRIDES.items():
        if env.get(env_name):
            _set_dotted(data, dotted, env[env_name])
    return Settings.model_validate(data)


def parse_cli_overrides(pairs: list[str]) -> dict[str, Any]:
    """Turn ["rag.chunk_size=40"] into {"rag.chunk_size": 40}; values are parsed as YAML scalars."""
    overrides: dict[str, Any] = {}
    for pair in pairs:
        key, separator, raw = pair.partition("=")
        if not separator:
            raise ValueError(f"expected key=value, got {pair!r}")
        overrides[key.strip()] = yaml.safe_load(raw)
    return overrides
