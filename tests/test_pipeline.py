"""Full pipeline with scripted providers: escalation, failures, rules baseline on synthetic PDFs."""

import pytest

from docintel.errors import LLMOutputError, LLMUnavailableError
from docintel.extract.grounding import Grounder
from docintel.fields import SPEC_BY_NAME, FieldKind
from docintel.llm import Tier
from docintel.pipeline import Pipeline
from docintel.synth.generator import DEFAULT_CASES, render_case

from .conftest import ScriptedProvider, case_pdf, field, make_settings, requires_tesseract

DIGITAL_IDS = [c.case_id for c in DEFAULT_CASES if not c.scan]


def answer_from_truth(data: bytes, truth: dict, *, wrong_total: str | None = None, cite: bool = True) -> dict:
    """A model answer built from ground truth.

    cite=True: line ids point at the line that prints each value (a good model).
    cite=False: every citation points at p1-l1 (a model that cites carelessly).
    """
    _, doc = Pipeline(make_settings()).read(data)
    grounder = Grounder(doc, make_settings(), ".")

    def ids(kind: FieldKind, value: str) -> list[str]:
        if not cite:
            return ["p1-l1"]
        found = grounder.ground(kind, value, [])
        return found.citation.line_ids if found.citation else []

    fields = {}
    for name, value in truth["fields"].items():
        if value is None:
            fields[name] = field(found=False)
        else:
            fields[name] = field(value=value, line_ids=ids(SPEC_BY_NAME[name].kind, value))
    if wrong_total:
        fields["total"] = field(value=wrong_total, line_ids=fields["total"]["line_ids"])
    items = [
        {"line_ids": ids(FieldKind.MONEY, it["amount"]), "description": it["description"],
         "quantity": it.get("quantity") or "", "unit_price": it.get("unit_price") or "", "amount": it["amount"]}
        for it in truth["line_items"]
    ]  # fmt: skip
    return {"document_type": truth["document_type"], "fields": fields, "line_items": items, "notes": ""}


def test_good_fast_answer_needs_no_escalation():
    data, truth = case_pdf("digital_classic_a")
    provider = ScriptedProvider(answer_from_truth(data, truth))
    provider.supports_escalation = True
    result = Pipeline(make_settings(), provider).process(data, "a.pdf")
    assert [a.tier for a in result.attempts] == ["fast"]
    assert result.values() == truth["fields"]
    assert result.decision.status == "auto_approved"


def test_careless_citations_are_corrected_but_trigger_a_second_look():
    data, truth = case_pdf("digital_classic_a")
    provider = ScriptedProvider(answer_from_truth(data, truth, cite=False))
    provider.supports_escalation = True
    result = Pipeline(make_settings(), provider).process(data, "a.pdf")
    # every value was relocated to the line that prints it ...
    assert result.fields["total"].citation.line_ids != ["p1-l1"]
    assert result.values() == truth["fields"]
    # ... but relocated values score 0.8, so the strong tier is asked to re-check
    assert [a.tier for a in result.attempts] == ["fast", "strong"]
    assert "citation_corrected" in {r.code for r in result.decision.reasons}


def test_escalation_replaces_a_bad_fast_answer_and_sends_feedback():
    data, truth = case_pdf("digital_classic_a")
    provider = ScriptedProvider(
        fast=answer_from_truth(data, truth, wrong_total="999.99"), strong=answer_from_truth(data, truth)
    )
    provider.supports_escalation = True
    result = Pipeline(make_settings(), provider).process(data, "a.pdf")
    assert [a.tier for a in result.attempts] == ["fast", "strong"]
    assert result.attempts[0].status == "needs_review"
    assert result.values()["total"] == truth["fields"]["total"]
    strong_request = next(r for r in provider.requests if r.tier is Tier.STRONG)
    assert "999.99" in strong_request.user  # the reviewer feedback names the bad value
    assert result.total_cost_usd == pytest.approx(0.002)


def test_escalation_disabled_by_setting():
    data, truth = case_pdf("digital_classic_a")
    provider = ScriptedProvider(answer_from_truth(data, truth, wrong_total="999.99"))
    provider.supports_escalation = True
    result = Pipeline(make_settings(escalation_enabled=False), provider).process(data, "a.pdf")
    assert [a.tier for a in result.attempts] == ["fast"]
    assert result.decision.status == "needs_review"


def test_invalid_output_on_fast_tier_is_recovered_by_strong():
    data, truth = case_pdf("digital_receipt_dr")
    provider = ScriptedProvider(fast=LLMOutputError("garbage"), strong=answer_from_truth(data, truth))
    provider.supports_escalation = True
    result = Pipeline(make_settings(), provider).process(data, "r.pdf")
    assert [a.status for a in result.attempts] == ["error", "auto_approved"]
    assert result.decision.status == "auto_approved"


def test_both_tiers_failing_yields_needs_review_not_a_crash():
    data, _ = case_pdf("digital_receipt_dr")
    provider = ScriptedProvider(fast=LLMOutputError("garbage"))
    provider.supports_escalation = True
    result = Pipeline(make_settings(), provider).process(data, "r.pdf")
    assert result.decision.status == "needs_review"
    assert "extraction_failed" in {r.code for r in result.decision.reasons}


def test_unavailable_provider_propagates():
    data, _ = case_pdf("digital_receipt_dr")
    with pytest.raises(LLMUnavailableError):
        Pipeline(make_settings(), ScriptedProvider(LLMUnavailableError("down"))).process(data, "r.pdf")


@pytest.mark.parametrize("case_id", DIGITAL_IDS)
def test_rules_baseline_never_auto_approves_a_wrong_document(case_id):
    spec = next(c for c in DEFAULT_CASES if c.case_id == case_id)
    data, truth = render_case(spec)
    result = Pipeline(make_settings(llm_provider="rules")).process(data, case_id)
    if spec.must_review:
        assert result.decision.status == "needs_review"
    if result.decision.status == "auto_approved":
        assert result.values() == truth["fields"]


@requires_tesseract
def test_scanned_document_end_to_end_with_rules():
    data, truth = case_pdf("scan_classic_skew4")
    result = Pipeline(make_settings(llm_provider="rules")).process(data, "scan.pdf")
    assert result.document_kind == "scanned"
    assert result.values()["total"] == truth["fields"]["total"]
    assert result.pages[0].quality.skew_deg == pytest.approx(-4.0, abs=0.3)
    assert result.timings_s["ingest_s"] > 0
