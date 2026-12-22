"""Single source of runtime configuration.

Every external boundary is selected here from environment variables, so agents and the
orchestrator never know whether they run on a laptop or on Cloud Run:

    APP_ENV=local|server|gcp      -> picks defaults for every backend below
        local   a developer's machine: demo data, demo passwords, built-in development secrets
        server  a real installation outside Google Cloud (docker-compose.prod.yml): same local backends, but no demo
                data, no passwordless sign-in, and it refuses to start without its own secrets
        gcp     Cloud Run with Pub/Sub, BigQuery, Secret Manager and Vertex AI
    CRM_ADAPTER=local_mock|generic_rest_crm
    EVENT_BUS=memory|pubsub
    VECTOR_STORE=local|bigquery
    SECRET_PROVIDER=env|gcp
    LLM_PROFILE=local-rules|local-ollama|gcp-vertex
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "data" / "seed").is_dir() and (parent / "Makefile").exists():
            return parent
    return Path.cwd()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["local", "server", "gcp"] = "local"
    log_level: str = "INFO"

    # ----- boundaries (None => derived from app_env) -----
    crm_adapter: Literal["local_mock", "generic_rest_crm"] = "local_mock"
    event_bus: Literal["memory", "pubsub"] | None = None
    vector_store: Literal["local", "bigquery"] | None = None
    secret_provider: Literal["env", "gcp"] | None = None
    llm_profile: str | None = None

    # ----- CRM -----
    crm_api_url: str = "http://127.0.0.1:8100"
    crm_mapping_file: str = ""  # generic_rest_crm field/endpoint mapping (YAML)
    crm_database_url: str = ""  # crm-api only; default sqlite under data/runtime

    # ----- MCP servers -----
    mcp_transport: Literal["http", "inprocess"] = "http"
    mcp_crm_read_url: str = "http://127.0.0.1:8101/mcp"
    mcp_crm_write_url: str = "http://127.0.0.1:8102/mcp"
    mcp_tariff_kb_url: str = "http://127.0.0.1:8103/mcp"

    # ----- orchestrator -----
    run_store_url: str = ""  # default sqlite under data/runtime
    batch_concurrency: int = 8
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # ----- LLM -----
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3:8b"
    ollama_embed_model: str = ""
    llm_timeout_s: float = 120.0

    # ----- GCP -----
    gcp_project: str = ""
    gcp_region: str = "us-east1"
    vertex_model_fast: str = "gemini-2.5-flash"
    vertex_model_pro: str = "gemini-2.5-pro"
    vertex_embed_model: str = "text-embedding-005"
    bq_dataset: str = "cargamesh"
    bq_kb_table: str = "tariff_kb"
    pubsub_topic_prefix: str = "cargamesh"
    pubsub_push_audience: str = ""
    pubsub_push_service_account: str = ""  # the only identity allowed to call /internal/pubsub/push on GCP

    # ----- secrets (names, resolved through the secret provider) -----
    hitl_signing_key_secret: str = "HITL_SIGNING_KEY"
    service_token_secret: str = "SERVICE_TOKEN"
    crm_api_key_secret: str = "CRM_API_KEY"
    # ----- courier CRM server (services/crm-api) -----
    orchestrator_url: str = "http://127.0.0.1:8000"  # CRM → CargaMesh orchestrator (the /v1/ai/* proxy)
    crm_auto_migrate: bool = True  # run Alembic migrations on start (set false when a release job migrates)
    dgii_simulator_processing_s: float = 0.0  # >0: the simulated DGII answers "En Proceso" for this long
    # PEM bundle with the CA certificates of the certification entities INDOTEL accredits. Required to receive e-CF in
    # production (scripts/fetch_indotel_cas.py builds it).
    dgii_trusted_ca_file: str = ""
    ecf_max_upload_mb: int = 10  # public e-CF receiver
    crm_public_url: str = ""  # https address of the CRM as other companies see it (shown for DGII's directory)
    crm_session_hours: int = 12
    # The dashboard's session cookie is sent over HTTPS only. Default: on everywhere except APP_ENV=local.
    session_cookie_secure: bool | None = None
    # APP_ENV=local only: POST /v1/auth/local-session signs the Mac app in without a password, from this machine only
    crm_local_autologin: bool = True

    data_dir: Path = Field(default_factory=lambda: _repo_root() / "data")

    @property
    def bus_backend(self) -> str:
        return self.event_bus or ("pubsub" if self.app_env == "gcp" else "memory")

    @property
    def vector_backend(self) -> str:
        return self.vector_store or ("bigquery" if self.app_env == "gcp" else "local")

    @property
    def secret_backend(self) -> str:
        return self.secret_provider or ("gcp" if self.app_env == "gcp" else "env")

    @property
    def llm_profile_name(self) -> str:
        return self.llm_profile or ("gcp-vertex" if self.app_env == "gcp" else "local-rules")

    @property
    def cookie_secure(self) -> bool:
        return self.app_env != "local" if self.session_cookie_secure is None else self.session_cookie_secure

    @property
    def seed_dir(self) -> Path:
        return self.data_dir / "seed"

    @property
    def runtime_dir(self) -> Path:
        path = self.data_dir / "runtime"
        path.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache
def get_settings() -> Settings:
    return Settings()
