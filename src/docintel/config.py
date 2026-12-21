"""Runtime configuration.

Every setting is read from the environment with the ``DOCINTEL_`` prefix (or from a
``.env`` file in the working directory). Switching LLM providers is one variable:

    DOCINTEL_LLM_PROVIDER=ollama      # default: local, offline, zero API spend
    DOCINTEL_LLM_PROVIDER=anthropic   # Claude Haiku 5.5 fast tier + Sonnet 5.5 escalation
    DOCINTEL_LLM_PROVIDER=rules       # deterministic regex baseline (CI, no model needed)

The Ollama defaults mirror ~/.qwen/settings.json on the development machine
(model ``qwen4``, 65 536-token context, 300 s timeout) so Qwen Code and this service
share one loaded model instead of forcing Ollama to reload it.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderName = Literal["ollama", "anthropic", "rules"]
OllamaThink = Literal["false", "true", "low", "medium", "high", "xhigh", "max"]
ClaudeEffort = Literal["low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DOCINTEL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---- Provider switch -------------------------------------------------------
    llm_provider: ProviderName = "ollama"
    escalation_enabled: bool = True

    # ---- Ollama (local) ----------------------------------------------------------
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_fast_model: str = "qwen4"
    ollama_strong_model: str = "qwen4"
    # One local model serves both tiers: the fast tier answers without thinking,
    # the escalation tier re-reads the document with thinking on.
    ollama_fast_think: OllamaThink = "false"
    ollama_strong_think: OllamaThink = "medium"
    ollama_num_ctx: int = 65536
    ollama_timeout_s: float = 300.0
    ollama_keep_alive: str = "30m"

    # ---- Anthropic (production) -------------------------------------------------
    anthropic_fast_model: str = "claude-haiku-5-5"
    anthropic_strong_model: str = "claude-sonnet-5-5"
    anthropic_fast_effort: ClaudeEffort = "low"
    anthropic_strong_effort: ClaudeEffort = "medium"
    anthropic_max_tokens: int = 16000
    anthropic_timeout_s: float = 120.0
    anthropic_max_retries: int = 2
    # Server-side refusal fallback on the Sonnet tier (beta). Haiku has none.
    anthropic_server_fallbacks: bool = True

    # ---- Ingestion -----------------------------------------------------------------
    max_upload_mb: int = 25
    max_pages: int = 20
    digital_min_words: int = 8
    force_ocr: bool = False
    ocr_dpi: int = 300
    ocr_workers: int = 4
    tesseract_cmd: str | None = None
    tesseract_lang: str = "eng"
    # PSM 6 (one uniform block): best word recall on the synthetic scans; PSM 3 drops
    # whole noisy regions, PSM 11 reads dashed rules as junk words. See TUTORIAL.md.
    tesseract_psm: int = 6

    # ---- Preprocessing (OpenCV) ---------------------------------------------------
    blur_threshold: float = 120.0
    severe_blur_threshold: float = 35.0
    deskew_max_angle: float = 15.0
    clahe: bool = False
    binarize: bool = False

    # ---- Verification & routing -------------------------------------------------
    auto_approve_threshold: float = 0.85
    required_fields: list[str] = Field(
        default_factory=lambda: ["vendor_name", "invoice_number", "invoice_date", "total"]
    )
    math_tolerance: Decimal = Decimal("0.01")
    date_order: Literal["MDY", "DMY"] = "MDY"
    dollar_currency: str = "USD"

    # ---- Service ---------------------------------------------------------------------
    api_key: SecretStr | None = None
    data_dir: Path = Path("data/runtime")
    max_concurrency: int = 2
    log_level: str = "INFO"
    log_json: bool = True

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
