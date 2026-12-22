"""One smoke test against a real model server. Skipped unless you ask for it:

LAB_LIVE_TESTS=1 LAB_LIVE_MODEL=qwen4 uv run pytest -m live
"""

from __future__ import annotations

import os

import pytest

from app.config import Settings
from app.pipeline import ChatRequest, run


@pytest.mark.live
@pytest.mark.skipif(
    os.environ.get("LAB_LIVE_TESTS") != "1", reason="set LAB_LIVE_TESTS=1 to call a real model"
)
@pytest.mark.parametrize(
    ("query", "fact"),
    [("What is the claim deadline for a damaged parcel?", "15"), ("Where is AWB-9941-STI?", "La Vega")],
)
def test_real_model_answers_from_its_sources(settings: Settings, query: str, fact: str) -> None:
    live = settings.with_overrides(
        {
            "llm.provider": os.environ.get("LAB_LIVE_PROVIDER", "ollama"),
            "llm.model": os.environ.get("LAB_LIVE_MODEL", "qwen4"),
            "llm.base_url": os.environ.get("LAB_LIVE_BASE_URL", ""),
            "llm.context_window": 8192,
        }
    )
    result = run(ChatRequest(query=query), live)
    assert result.status == "answered" and fact in result.answer
    assert result.grounding and not result.grounding.unknown_citations
