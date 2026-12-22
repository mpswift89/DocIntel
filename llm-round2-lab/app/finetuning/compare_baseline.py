"""Prompting vs RAG vs SQL vs fine-tuning, tested on three tasks instead of argued about.

Role: show where each technique stops working, using this repo's own components.
Production failure mode: fine-tuning on facts. The model answers fluently from last month's data, there is no source
    to check, and each policy change needs a new training run.
Interview talking point: "Fine-tune for behaviour, retrieve for knowledge, call tools for state. If the answer can
    change before the next training run, it does not belong in the weights."

The three tasks:
    live_status    a parcel moves between two questions      -> needs a tool
    policy_change  a policy document is edited               -> needs retrieval
    house_format   every reply in the same shape and tone    -> prompting works, tuning makes it cheaper

The "sft" approach is a stand-in called FrozenModel: it returns the closest answer from its training data. It has
the two properties that matter here (consistent style, facts frozen at training time) and it is NOT a measurement of a
tuned model. To test a real one, serve it and pass its name: --tuned-model my-model.

Usage: python -m app.finetuning.compare_baseline [--tuned-model NAME]
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tempfile
from pathlib import Path

from pydantic import BaseModel

from app.config import Settings, load_settings
from app.finetuning.dataset_builder import CLOSING, OPENING, TONE, TONE_SYSTEM, similarity
from app.llm.decoding import DecodingParams
from app.llm.provider import LLMError, LLMRequest, Message, Provider, make_provider
from app.llm.structured import generate_structured
from app.observability import configure_logging
from app.prompting.composer import compose, load_template
from app.rag.citations import Source, strip_citations
from app.rag.search import search
from app.schemas import SupportAnswer
from app.tools.courier_tools import CourierTools
from app.tools.seed_db import advance, seed

STATUS_QUESTION = "Where is AWB-9941-SDQ?"
POLICY_QUESTION = "What is the claim deadline for a damaged parcel?"
RULE_RE = re.compile(r"damaged parcel must be filed within (\d+) calendar days")


class FreshnessRow(BaseModel):
    task: str
    approach: str
    before_change: bool  # correct before the world changed
    after_change: bool  # correct after it changed
    answer_after: str
    to_update: str  # what it takes to become correct again


class FormatRow(BaseModel):
    approach: str
    first_try_valid: float
    house_style: float
    avg_prompt_tokens: float
    note: str


class BoundaryReport(BaseModel):
    provider: str
    tuned_model: str
    freshness: list[FreshnessRow]
    formatting: list[FormatRow]
    guide: list[tuple[str, str, str]]  # (need, technique, reason)


GUIDE = [
    ("The answer changes by the minute (status, balance)", "Tool / SQL", "Only the system of record is correct right now."),
    ("The answer is in documents that change sometimes", "RAG", "Edit the file and re-ingest; every answer has a source."),
    ("Behaviour: tone, format, labels", "Prompt first, then SFT", "Tune once the prompt is stable, and long examples cost too much."),
    ("Two acceptable answers, one preferred", "DPO after SFT", "Preferences are easier to compare than to describe."),
]  # fmt: skip


class FrozenModel:
    """Stand-in for a fine-tuned model: answers with the closest training example, whatever has changed since."""

    def __init__(self, examples: list[tuple[str, str]]) -> None:
        self.examples = examples

    def answer(self, question: str) -> str:
        return max(self.examples, key=lambda example: similarity(question, example[0]))[1]


def _from_sources(question: str, sources: list[Source], settings: Settings, provider: Provider) -> str:
    prompt = compose(question, sources, [], settings)
    request = LLMRequest(messages=prompt.messages, params=DecodingParams.from_config(settings.decoding))
    value = generate_structured(provider, request, SupportAnswer, settings.structured).value
    return strip_citations(value.answer) if value else "(no valid answer)"


def _tuned_answer(question: str, frozen: FrozenModel, tuned: Provider | None) -> str:
    if tuned is None:
        return frozen.answer(question)
    messages = [
        Message(role="system", content=TONE_SYSTEM),
        Message(role="user", content=f"Customer: {question}"),
    ]
    return tuned.complete(LLMRequest(messages=messages, params=DecodingParams(max_tokens=200))).text


def compare_boundaries(
    settings: Settings, provider: Provider | None = None, tuned_model: str | None = None
) -> BoundaryReport:
    provider = provider or make_provider(settings)
    tuned = None
    if tuned_model:
        if settings.llm.provider == "mock":
            raise ValueError(
                "--tuned-model needs a real provider: set LLM_PROVIDER to ollama or openai_compat"
            )
        tuned = make_provider(settings.with_overrides({"llm.model": tuned_model}))
    with tempfile.TemporaryDirectory() as folder:
        # Work on copies: this experiment edits a policy and moves parcels.
        sandbox = Path(folder)
        docs, db_path = sandbox / "docs", sandbox / "courier.db"
        shutil.copytree(settings.path(settings.app.docs_dir), docs)
        seed(db_path)
        local = settings.with_overrides(
            {"app.docs_dir": str(docs), "app.db_path": str(db_path), "app.index_dir": str(sandbox / "index")}
        )
        freshness = _live_status(local, provider, tuned) + _policy_change(local, provider, tuned)
    return BoundaryReport(
        provider=settings.llm.provider,
        tuned_model=tuned_model or "FrozenModel (stand-in, not a real tuned model)",
        freshness=freshness,
        formatting=_house_format(settings, provider),
        guide=GUIDE,
    )


def _live_status(settings: Settings, provider: Provider, tuned: Provider | None) -> list[FreshnessRow]:
    db_path = settings.path(settings.app.db_path)
    tools = CourierTools(db_path, settings.app.as_of_date)
    snapshot = tools.get_package_status("AWB-9941-SDQ").text  # what an index or a training set would contain
    frozen = FrozenModel([(STATUS_QUESTION, f"{OPENING} {snapshot} {CLOSING}")])

    def ask() -> dict[str, str]:
        live = tools.get_package_status("AWB-9941-SDQ")
        return {
            "sql_tool": _from_sources(STATUS_QUESTION, [Source(source_id=live.source_id, text=live.text)], settings, provider),
            "rag": _from_sources(STATUS_QUESTION, [Source(source_id="live-AWB-9941-SDQ#000", text=snapshot)], settings, provider),
            "sft": _tuned_answer(STATUS_QUESTION, frozen, tuned),
        }  # fmt: skip

    before = ask()
    advance(db_path)  # customs releases the parcel
    after = ask()
    updates = {"sql_tool": "nothing", "rag": "re-ingest after every scan", "sft": "retrain after every scan"}
    return [
        FreshnessRow(
            task="live_status",
            approach=name,
            before_change="held by customs" in before[name],
            after_change="in transit" in after[name] and "held by customs" not in after[name],
            answer_after=after[name],
            to_update=updates[name],
        )  # fmt: skip
        for name in updates
    ]


def _policy_change(settings: Settings, provider: Provider, tuned: Provider | None) -> list[FreshnessRow]:
    path = settings.path(settings.app.docs_dir) / "claims-2026.md"
    text = path.read_text(encoding="utf-8")
    rule = RULE_RE.search(text)
    if rule is None:
        raise ValueError("claims-2026.md no longer states the deadline for damaged parcels; update RULE_RE")
    old, new = f"{rule[1]} calendar days", f"{int(rule[1]) + 5} calendar days"
    frozen = FrozenModel([(POLICY_QUESTION, f"{OPENING} A claim for a {rule[0]} of delivery. {CLOSING}")])

    def ask() -> dict[str, str]:
        found = search(POLICY_QUESTION, settings).selected
        sources = [Source(source_id=hit.chunk.chunk_id, text=hit.chunk.text) for hit in found]
        return {
            "rag": _from_sources(POLICY_QUESTION, sources, settings, provider),
            "prompt_only": _from_sources(POLICY_QUESTION, [], settings, provider),
            "sft": _tuned_answer(POLICY_QUESTION, frozen, tuned),
        }

    before = ask()
    # This edit is the whole update: search() notices the changed fingerprint and rebuilds the index from the new file.
    path.write_text(text.replace(rule[0], rule[0].replace(old, new)), encoding="utf-8")
    after = ask()
    updates = {
        "rag": "edit the file and re-ingest (seconds)",
        "prompt_only": "paste the policy into the prompt",
        "sft": "new data, new training run, new eval",
    }
    return [
        FreshnessRow(
            task="policy_change",
            approach=name,
            before_change=old in before[name],
            after_change=new in after[name],
            answer_after=after[name],
            to_update=updates[name],
        )
        for name in updates
    ]


def _house_format(settings: Settings, provider: Provider) -> list[FormatRow]:
    rows = []
    notes = {
        "v1_minimal": "asks for JSON without a schema",
        "v2_role_constraints": "rules and schema, no examples",
        "v3_few_shot_structured": "examples teach shape and tone, and are paid for on every call",
    }
    cases = [(messages[0], fact) for _, messages, fact in TONE]
    for template in notes:
        local = settings.with_overrides({"prompt.template": template})
        valid, styled, tokens = 0, 0, 0
        for number, (question, fact) in enumerate(cases):
            prompt = compose(question, [Source(source_id=f"fact#{number:03d}", text=fact)], [], local)
            request = LLMRequest(messages=prompt.messages, params=DecodingParams.from_config(local.decoding))
            result = generate_structured(provider, request, SupportAnswer, local.structured)
            valid += result.first_try_valid
            answer = result.value.answer if result.value else ""
            styled += answer.startswith(OPENING)
            tokens += sum(a.response.prompt_tokens for a in result.attempts)
        rows.append(
            FormatRow(
                approach=load_template(template).id,
                first_try_valid=valid / len(cases),
                house_style=styled / len(cases),
                avg_prompt_tokens=round(tokens / len(cases), 1),
                note=notes[template],
            )  # fmt: skip
        )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--tuned-model", help="name of a served fine-tuned model")
    args = parser.parse_args()
    configure_logging("ERROR")
    try:
        report = compare_boundaries(load_settings(), tuned_model=args.tuned_model)
    except (ValueError, LLMError) as exc:
        sys.exit(str(exc))
    print(f"provider={report.provider}   sft = {report.tuned_model}\n")
    print(f"{'task':<15}{'approach':<13}{'before':<8}{'after':<8}to become correct again")
    for row in report.freshness:
        marks = ["ok" if ok else "WRONG" for ok in (row.before_change, row.after_change)]
        print(f"{row.task:<15}{row.approach:<13}{marks[0]:<8}{marks[1]:<8}{row.to_update}")
    print(f"\n{'house_format':<26}{'valid JSON 1st try':>20}{'house style':>14}{'prompt tokens':>16}")
    for fmt in report.formatting:
        print(
            f"{fmt.approach:<26}{fmt.first_try_valid:>20.0%}{fmt.house_style:>14.0%}{fmt.avg_prompt_tokens:>16}"
        )
    print("\nWhich technique when")
    for need, technique, reason in report.guide:
        print(f"  {need:<52}{technique:<25}{reason}")


if __name__ == "__main__":
    main()
