"""The rewrite loop: it must help weak searches, cost nothing on good ones, and always stop."""

from __future__ import annotations

import json

import pytest

from app.config import Settings
from app.llm.provider import make_provider
from app.pipeline import ChatRequest, run
from app.rag.agentic import agentic_search, merge
from app.rag.search import search
from tests.conftest import ScriptedProvider

WEAK = "Mi caja llegó rota"
GOOD = "claim for a damaged parcel deadline"


@pytest.fixture
def on(settings: Settings) -> Settings:
    return settings.with_overrides({"rag.rewrite.enabled": True, "rag.rewrite.min_strength": 0.45})


def reply(query: str) -> str:
    return json.dumps({"query": query})


def test_a_good_search_costs_no_model_call(on: Settings) -> None:
    provider = ScriptedProvider(on, [])
    result = agentic_search(GOOD, on, provider)
    assert result.stop_reason == "strong_enough" and not provider.requests
    assert result.found.selected == search(GOOD, on).selected


def test_a_weak_search_gets_a_second_chance(on: Settings) -> None:
    provider = ScriptedProvider(on, [reply(GOOD)])
    result = agentic_search(WEAK, on, provider)
    assert [step.query for step in result.steps] == [WEAK, GOOD]
    assert result.steps[1].leads and result.steps[1].strength > result.steps[0].strength
    assert result.found.selected[0].chunk.chunk_id == "claims-2026#000"
    assert result.found.selected[0].final_rank == 1
    # The model sees what was tried, inside a tag that marks it as data.
    assert f"<question>\n{WEAK}\n</question>" in provider.requests[0].messages[-1].content


def test_the_first_search_is_not_thrown_away(on: Settings) -> None:
    """A rewrite about the wrong topic can score high. The best chunk of the first search must survive it."""
    first = search(WEAK, on).candidates[0].chunk.chunk_id
    result = agentic_search(WEAK, on, ScriptedProvider(on, [reply("late fee on the unpaid balance")]))
    assert first in [hit.chunk.chunk_id for hit in result.found.selected]


def test_merge_takes_turns_without_repeating(on: Settings) -> None:
    a, b = search("late fee", on), search("partial payments", on)
    ids = [hit.chunk.chunk_id for hit in merge([a, b], 4).candidates]
    assert ids[0] == a.candidates[0].chunk.chunk_id
    assert len(ids) == len(set(ids)) == len({h.chunk.chunk_id for h in a.candidates + b.candidates})


@pytest.mark.parametrize("budget", [0, 1, 2])
def test_the_budget_is_a_hard_limit(on: Settings, budget: int) -> None:
    never_happy = on.with_overrides({"rag.rewrite.min_strength": 1.0, "rag.rewrite.max_rewrites": budget})
    provider = ScriptedProvider(on, [reply(f"unrelated words {n}") for n in range(9)])
    result = agentic_search(WEAK, never_happy, provider)
    assert len(provider.requests) == budget and result.stop_reason == "budget_used"


def test_repeating_itself_ends_the_loop(on: Settings) -> None:
    twice = on.with_overrides({"rag.rewrite.min_strength": 1.0, "rag.rewrite.max_rewrites": 3})
    provider = ScriptedProvider(on, [reply(WEAK.upper()), reply("never asked")])
    result = agentic_search(WEAK, twice, provider)
    assert result.stop_reason == "no_new_query" and len(provider.requests) == 1


def test_a_broken_rewrite_falls_back_to_the_first_search(on: Settings) -> None:
    rounds = 1 + on.structured.max_repairs
    result = agentic_search(WEAK, on, ScriptedProvider(on, ["not json"] * rounds))
    assert result.stop_reason == "rewrite_failed"
    assert result.found.selected == search(WEAK, on).selected


def test_the_pipeline_shows_and_bills_the_rewrite(on: Settings) -> None:
    query = "How long do I have to complain about a smashed box?"
    strict = on.with_overrides({"rag.rewrite.min_strength": 0.99})
    before, after = (
        run(ChatRequest(query=query), s, make_provider(s))
        for s in (on.with_overrides({"rag.rewrite.enabled": False}), strict)
    )
    stage = after.trace.get("rewrite")
    assert stage and len(stage.detail["steps"]) == 2 and stage.ms > 0
    assert before.trace.get("rewrite") is None
    assert after.usage.llm_calls > before.usage.llm_calls
