"""Live tests against the real local model. Skipped unless DOCINTEL_LIVE_TESTS=1.

DOCINTEL_LIVE_TESTS=1 uv run pytest -m live
"""

import os

import pytest

from docintel.pipeline import Pipeline

from .conftest import case_pdf, make_settings, requires_tesseract

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("DOCINTEL_LIVE_TESTS") != "1", reason="set DOCINTEL_LIVE_TESTS=1"),
]


@pytest.fixture(scope="module")
def pipeline():
    p = Pipeline(make_settings(llm_provider="ollama"))
    health = p.provider.health()
    if not health["ok"]:
        pytest.skip(f"Ollama not ready: {health}")
    return p


@pytest.mark.parametrize("case_id", ["digital_modern_eu", "digital_receipt_dr"])
def test_live_digital(pipeline, case_id):
    data, truth = case_pdf(case_id)
    result = pipeline.process(data, case_id)
    assert result.values() == truth["fields"]
    assert result.decision.status == "auto_approved"


@requires_tesseract
def test_live_rotated_scan(pipeline):
    data, truth = case_pdf("scan_classic_rot90")
    result = pipeline.process(data, "scan")
    assert result.values() == truth["fields"]


def test_live_math_error_is_never_auto_approved(pipeline):
    data, _ = case_pdf("defect_math_total")
    result = pipeline.process(data, "defect")
    assert result.decision.status == "needs_review"
    assert "math_mismatch" in {r.code for r in result.decision.hard_reasons}
