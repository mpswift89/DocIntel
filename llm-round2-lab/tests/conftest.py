from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

# Set before any app module is imported: tests must not depend on the developer's .env or call a real model.
os.environ.update(
    {"LLM_PROVIDER": "mock", "LLM_MODEL": "mock-courier-1", "EMBEDDING_BACKEND": "hash", "LOG_LEVEL": "ERROR"}
)
for name in ("LAB_CONFIG", "LLM_BASE_URL", "LLM_CONTEXT_WINDOW", "QDRANT_URL"):
    os.environ[name] = ""

import pytest  # noqa: E402

from app.config import Settings, load_settings  # noqa: E402
from app.llm.provider import LLMRequest, LLMResponse, Provider, StreamItem  # noqa: E402
from app.observability import configure_logging  # noqa: E402
from app.tools.seed_db import seed  # noqa: E402

configure_logging("ERROR")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Default config with its own database, index and report folder, so tests never touch your lab data."""
    db_path = tmp_path / "courier.db"
    seed(db_path)
    return load_settings().with_overrides(
        {
            "app.db_path": str(db_path),
            "app.index_dir": str(tmp_path / "index"),
            "app.reports_dir": str(tmp_path / "reports"),
            "app.finetuning_dir": str(tmp_path / "finetuning"),
            "mock.decode_ms_per_token": 0,
        }
    )


class ScriptedProvider(Provider):
    """Returns prepared replies in order and records every request."""

    name = "scripted"

    def __init__(self, settings: Settings, replies: list[str]) -> None:
        super().__init__(settings, sleep=lambda _: None)
        self.replies = list(replies)
        self.requests: list[LLMRequest] = []

    def _complete_once(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            text=self.replies.pop(0), finish_reason="stop", prompt_tokens=10, completion_tokens=5,
            usage_source="provider", latency_ms=1.0, cost_usd=0.001, provider=self.name, model="scripted",
        )  # fmt: skip

    def _stream_once(self, request: LLMRequest) -> Iterator[StreamItem]:
        response = self._complete_once(request)
        yield from (response.text[i : i + 5] for i in range(0, len(response.text), 5))
        yield response
