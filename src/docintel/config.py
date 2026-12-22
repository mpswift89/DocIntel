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

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderName = Literal["ollama", "anthropic", "rules"]
OllamaThink = Literal["false", "true", "low", "medium", "high", "xhigh", "max"]
ClaudeEffort = Literal["low", "medium", "high", "xhigh", "max"]


class ApiKey(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    role: str
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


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
    # Short answers (extract/compact.py): the same values in about a third of the tokens.
    ollama_compact: bool = True
    ollama_think_tokens: int = 2500  # most answers that thinking improves need fewer than 1,500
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
    ocr_max_megapixels: float = 8.5  # for photos; a Letter page at 300 dpi has 8.4
    ocr_workers: int = 4
    tesseract_cmd: str | None = None
    tesseract_lang: str = "eng"
    # PSM 6 (one uniform block): best word recall on the synthetic scans; PSM 3 drops
    # whole noisy regions, PSM 11 reads dashed rules as junk words. See TUTORIAL.md.
    tesseract_psm: int = 6

    # ---- Preprocessing (OpenCV) ---------------------------------------------------
    blur_threshold: float = 120.0
    severe_blur_threshold: float = 35.0
    photo_blur_threshold: float = 30.0  # phone photos: see preprocess()
    photo_severe_blur_threshold: float = 12.0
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
    # Authentication: see api/auth.py. With none of these, only local calls are served.
    api_key: SecretStr | None = None
    api_keys: list[ApiKey] = Field(default_factory=list)
    oidc_issuer: str = ""  # e.g. https://login.microsoftonline.com/<tenant>/v2.0
    oidc_audience: str = ""  # the application id registered at the identity provider
    oidc_jwks_url: str = ""
    oidc_role_claim: str = "roles"
    oidc_role_map: dict[str, str] = Field(default_factory=dict)  # {"AP-Reviewers": "reviewer"}
    # Delete finished documents and their extracted data after this many days (None = keep). The audit log stays.
    retention_days: int | None = Field(default=None, ge=1)
    data_dir: Path = Path("data/runtime")
    max_concurrency: int = 2
    log_level: str = "INFO"
    log_json: bool = True

    @property
    def auth_enabled(self) -> bool:
        return bool(self.api_key or self.api_keys or self.oidc_issuer)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
