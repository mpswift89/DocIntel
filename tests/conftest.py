"""Shared fixtures. Every test runs offline: no network and no model."""

from __future__ import annotations

import shutil
from functools import cache

import pytest

from docintel.config import Settings
from docintel.ingest.layout import assemble_lines
from docintel.llm.base import LLMProvider, LLMRequest, LLMResponse, Tier
from docintel.models import BBox, DocumentText, PageInfo, Word
from docintel.synth.generator import DEFAULT_CASES, render_case

HAS_TESSERACT = shutil.which("tesseract") is not None
requires_tesseract = pytest.mark.skipif(not HAS_TESSERACT, reason="tesseract binary not installed")


def make_settings(**overrides) -> Settings:
    """Settings isolated from the developer's .env and DOCINTEL_* variables."""
    base = {"llm_provider": "rules", "log_json": False}
    return Settings(_env_file=None, **(base | overrides))


@pytest.fixture
def settings(tmp_path) -> Settings:
    return make_settings(data_dir=tmp_path / "runtime")


CASES = {c.case_id: c for c in DEFAULT_CASES}


@cache
def case_pdf(case_id: str) -> tuple[bytes, dict]:
    """Render one synthetic case (cached for the whole session)."""
    return render_case(CASES[case_id])


def doc_from_rows(rows: list[str], *, conf: float | None = None, page: int = 1) -> DocumentText:
    """Build a DocumentText from text rows. Two spaces in a row become a column gap."""
    words: list[Word] = []
    for r, row in enumerate(rows):
        x = 50.0
        for token in row.split(" "):
            if token == "":
                x += 14
                continue
            width = len(token) * 6.0
            y = 100 + r * 20
            words.append(Word(text=token, bbox=BBox(x0=x, y0=y, x1=x + width, y1=y + 10), conf=conf))
            x += width + 4
    lines = assemble_lines(words, page, "ocr" if conf is not None else "digital")
    info = PageInfo(
        number=page,
        width_pt=612,
        height_pt=792,
        route="scanned" if conf is not None else "digital",
        route_reason="test",
        text_layer_words=len(words),
        image_coverage=0.0,
    )
    return DocumentText(pages=[info], lines=lines)


INVOICE_ROWS = [
    "Harbor & Pine Hardware  INVOICE",
    "77 Mill Street  Invoice #:  INV-2026-0042",
    "Portland, ME 04101  Invoice Date:  03/15/2026",
    "Due Date:  04/14/2026",
    "BILL TO",
    "Riverside Dental Group",
    "Description  Qty  Unit Price  Amount",
    "Copy paper, letter, 10 reams  2  $45.00  $90.00",
    "LED desk lamp  1  $30.50  $30.50",
    "Subtotal  $120.50",
    "Sales Tax (8.25%)  $9.94",
    "Total Due  $130.44",
    "Payment terms: Net 30. All amounts in USD.",
]


def field(found: bool = True, value: str = "", line_ids: list[str] | None = None, confidence: str = "high") -> dict:
    return {"found": found, "line_ids": line_ids or [], "value": value, "confidence": confidence}


def answer_for_invoice_rows(**overrides) -> dict:
    """A correct model answer for INVOICE_ROWS (line ids p1-l1 ... p1-l13)."""
    fields = {
        "vendor_name": field(value="Harbor & Pine Hardware", line_ids=["p1-l1"]),
        "customer_name": field(value="Riverside Dental Group", line_ids=["p1-l6"]),
        "invoice_number": field(value="INV-2026-0042", line_ids=["p1-l2"]),
        "invoice_date": field(value="03/15/2026", line_ids=["p1-l3"]),
        "due_date": field(value="04/14/2026", line_ids=["p1-l4"]),
        "currency": field(value="$", line_ids=["p1-l12"]),
        "subtotal": field(value="$120.50", line_ids=["p1-l10"]),
        "discount": field(found=False),
        "shipping": field(found=False),
        "tax_rate": field(value="8.25%", line_ids=["p1-l11"]),
        "tax_amount": field(value="$9.94", line_ids=["p1-l11"]),
        "total": field(value="$130.44", line_ids=["p1-l12"]),
    }
    fields.update(overrides)
    return {
        "document_type": "invoice",
        "fields": fields,
        "line_items": [
            {"line_ids": ["p1-l8"], "description": "Copy paper, letter, 10 reams", "quantity": "2",
             "unit_price": "$45.00", "amount": "$90.00"},
            {"line_ids": ["p1-l9"], "description": "LED desk lamp", "quantity": "1", "unit_price": "$30.50",
             "amount": "$30.50"},
        ],
        "notes": "",
    }  # fmt: skip


class ScriptedProvider(LLMProvider):
    """Returns canned JSON (or raises) per tier and records every request."""

    name = "scripted"

    def __init__(self, fast, strong=None):
        self.responses = {Tier.FAST: fast, Tier.STRONG: strong if strong is not None else fast}
        self.requests: list[LLMRequest] = []

    def model_for(self, tier: Tier) -> str:
        return f"scripted-{tier}"

    def complete_json(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        r = self.responses[request.tier]
        if callable(r) and not isinstance(r, dict):
            r = r(request)
        if isinstance(r, Exception):
            raise r
        return LLMResponse(data=r, provider=self.name, model=self.model_for(request.tier), tier=request.tier,
                           latency_s=0.01, input_tokens=100, output_tokens=50, cost_usd=0.001)  # fmt: skip
