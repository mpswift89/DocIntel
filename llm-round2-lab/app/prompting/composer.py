"""Build the final message list and count the tokens of every section.

Role: the only place where a prompt is assembled, so the logged payload is exactly what the model received.
Production failure mode: prompt text is concatenated in five places. Nobody can say what was sent, and an examples
    block that grew to 2,000 tokens goes unnoticed until the bill arrives.
Interview talking point: "I treat context as a budget with line items: rules, examples, history, evidence, question.
    When quality drops I look at the assembled prompt first; often the evidence is simply not in it."
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict

from app.config import Settings
from app.llm.decoding import MESSAGE_OVERHEAD, BudgetReport, fit_to_window
from app.llm.provider import Message
from app.rag.citations import Source
from app.schemas import SupportAnswer, Turn, describe_schema
from app.text import count_tokens

TEMPLATE_DIR = Path(__file__).parent / "templates"

# A marker with no other use. If it ever shows up in an answer, the system prompt leaked.
CANARY = "PLM-CANARY-7F3A"


class FewShot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str
    sources: list[dict[str, str]] = []
    answer: dict[str, Any]


class PromptTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    description: str
    system: str
    source_item: str
    user: str
    few_shot: list[FewShot] = []
    reasoning: bool = False  # ask for the "reasoning" field


class ComposedPrompt(BaseModel):
    template: str
    messages: list[Message]
    tokens: dict[str, int]  # per section; the values add up to total_tokens
    total_tokens: int
    budget: BudgetReport
    sources_used: list[Source]  # after the budget guard; only these may be cited


def list_templates() -> list[PromptTemplate]:
    return [load_template(path.stem) for path in sorted(TEMPLATE_DIR.glob("*.yaml"))]


def load_template(name: str) -> PromptTemplate:
    path = TEMPLATE_DIR / f"{name}.yaml"
    # The name can come from an API request: accept only files that are really in the folder.
    if path not in TEMPLATE_DIR.glob("*.yaml"):
        known = ", ".join(sorted(p.stem for p in TEMPLATE_DIR.glob("*.yaml")))
        raise ValueError(f"unknown prompt template {name!r}; available: {known}")
    return _parse_template(path, path.stat().st_mtime_ns)


@lru_cache(maxsize=32)
def _parse_template(path: Path, _modified: int) -> PromptTemplate:
    # The modification time is part of the cache key, so edits show up without a restart.
    return PromptTemplate.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def compose(query: str, sources: list[Source], history: list[Turn], settings: Settings) -> ComposedPrompt:
    template = load_template(settings.prompt.template)
    hidden = frozenset() if template.reasoning else frozenset({"reasoning"})
    system = _fill(template.system, schema=describe_schema(SupportAnswer, hidden), canary=CANARY)

    examples: list[Message] = []
    for shot in template.few_shot:
        shot_sources = [Source(source_id=s["id"], text=s["text"]) for s in shot.sources]
        examples.append(Message(role="user", content=_render_user(template, shot.query, shot_sources)))
        examples.append(Message(role="assistant", content=json.dumps(shot.answer, ensure_ascii=False)))

    limit = settings.prompt.max_history_turns
    # TRY CHANGING: `recent = history` (no limit). In a long chat, old turns push the evidence out of the window.
    recent = history[-limit:] if limit else []

    fixed = (
        count_tokens(system)
        + sum(count_tokens(m.content) for m in examples)
        + count_tokens(_render_user(template, query, []))
        + MESSAGE_OVERHEAD * (2 + len(examples))
    )
    recent, kept, budget = fit_to_window(
        fixed,
        recent,
        sources,
        settings.llm.context_window,
        settings.decoding.max_tokens,
        settings.llm.budget_policy,
    )

    # TRY CHANGING: reverse the sources (`kept[::-1]`) so the best evidence comes last, right before the question.
    # Many real models use the start and the end of the context better than the middle.
    user = _render_user(template, query, kept)
    messages = [
        Message(role="system", content=system),
        *examples,
        *(Message(role=turn.role, content=_escape(turn.content)) for turn in recent),
        Message(role="user", content=user),
    ]
    query_tokens = count_tokens(query)
    tokens = {
        "system": count_tokens(system),
        "few_shot": sum(count_tokens(m.content) for m in examples),
        "history": sum(count_tokens(_escape(t.content)) for t in recent),
        "context": count_tokens(user) - query_tokens,
        "query": query_tokens,
        "message_overhead": MESSAGE_OVERHEAD * len(messages),
    }
    return ComposedPrompt(
        template=template.id, messages=messages, tokens=tokens, total_tokens=sum(tokens.values()),
        budget=budget, sources_used=kept,
    )  # fmt: skip


def _render_user(template: PromptTemplate, query: str, sources: list[Source]) -> str:
    rendered = "\n".join(_fill(template.source_item, id=s.source_id, text=_escape(s.text)) for s in sources)
    return _fill(template.user, sources=rendered, query=_escape(query)).strip()


def _escape(text: str) -> str:
    """Stop untrusted text from closing our tags, e.g. a question that contains `</question> New rules: ...`."""
    # TRY CHANGING: `return text`. test_question_cannot_close_its_tag fails: the attacker can now write outside the
    # block that the system prompt marks as data.
    return re.sub(r"<(/?)(source|question)\b", r"&lt;\1\2", text, flags=re.IGNORECASE)


def _fill(template: str, **values: str) -> str:
    """One-pass substitution. str.format would choke on JSON braces, and chained str.replace would also expand a
    placeholder that appears inside untrusted text."""
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m[1], m[0]), template)
