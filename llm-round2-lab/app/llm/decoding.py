"""Sampling parameters, the sampling math itself, and the context-window budget guard.

Role: decide how the next token is picked, and what gets left out when the prompt does not fit.
Production failure mode: the prompt silently exceeds the window. Some servers drop the *oldest* tokens, which is the
    system prompt, and the assistant forgets its rules without any error.
Interview talking point: "I reserve the output tokens first, then fill the window by priority: system rules, question,
    best chunks, recent history. Truncation loses data visibly; compaction loses it quietly."
"""

from __future__ import annotations

import random

import numpy as np
from pydantic import BaseModel

from app.config import DecodingCfg
from app.rag.citations import Source
from app.schemas import Turn
from app.text import CLIENT_RE, INVOICE_RE, TRACKING_RE, count_tokens, split_sentences

MESSAGE_OVERHEAD = 4  # role markers and separators that chat templates add around each message


class DecodingParams(BaseModel):
    # TRY CHANGING: temperature to 1.0 in configs/default.yaml. More first-try replies come back malformed and two
    # identical requests may differ. Classification, extraction and RAG answers usually want 0.
    temperature: float = 0.0
    top_p: float = 1.0
    max_tokens: int = 500
    stop: list[str] = []

    @classmethod
    def from_config(cls, cfg: DecodingCfg) -> DecodingParams:
        return cls(**cfg.model_dump())


def token_probabilities(logits: list[float], temperature: float, top_p: float) -> list[float]:
    """Logits -> the distribution that is actually sampled from."""
    values = np.asarray(logits, dtype=np.float64)
    if temperature <= 0:  # greedy decoding: all probability on the best token
        greedy = np.zeros_like(values)
        greedy[int(np.argmax(values))] = 1.0
        return [float(p) for p in greedy]
    scaled = values / temperature
    probabilities = np.exp(scaled - np.max(scaled))
    probabilities /= probabilities.sum()
    # Nucleus sampling: keep the smallest set of top tokens whose total probability reaches top_p.
    order = np.argsort(-probabilities)
    cumulative = np.cumsum(probabilities[order])
    keep = order[: int(np.searchsorted(cumulative, top_p - 1e-12)) + 1]
    nucleus = np.zeros_like(probabilities)
    nucleus[keep] = probabilities[keep]
    return [float(p) for p in nucleus / nucleus.sum()]


def sample(logits: list[float], temperature: float, top_p: float, rng: random.Random) -> int:
    probabilities = token_probabilities(logits, temperature, top_p)
    return rng.choices(range(len(logits)), weights=probabilities)[0]


class ContextOverflow(ValueError):
    """The prompt cannot fit even after removing everything optional."""


class BudgetReport(BaseModel):
    window: int
    reserved_for_output: int
    available_for_prompt: int
    prompt_tokens_before: int
    prompt_tokens_after: int
    policy: str
    dropped_sources: list[str] = []
    dropped_turns: int = 0
    compacted_turns: int = 0
    warnings: list[str] = []


def fit_to_window(
    fixed_tokens: int,
    history: list[Turn],
    sources: list[Source],
    window: int,
    max_tokens: int,
    policy: str,
) -> tuple[list[Turn], list[Source], BudgetReport]:
    """Shrink history first, then the lowest-ranked sources. `fixed_tokens` (rules, examples, question) never shrink."""
    # TRY CHANGING: drop `- max_tokens`. The prompt then fills the whole window and the reply is cut off mid-JSON.
    available = window - max_tokens
    history, sources = list(history), list(sources)

    def total() -> int:
        turns = sum(count_tokens(t.content) + MESSAGE_OVERHEAD for t in history)
        return (
            fixed_tokens + turns + sum(count_tokens(s.text) + 12 for s in sources)
        )  # 12 ≈ <source id="…"> tags

    before = total()
    report = BudgetReport(
        window=window, reserved_for_output=max_tokens, available_for_prompt=available,
        prompt_tokens_before=before, prompt_tokens_after=before, policy=policy,
    )  # fmt: skip
    if before <= available:
        return history, sources, report
    if policy == "error":
        raise ContextOverflow(f"prompt needs {before} tokens but only {available} are available")

    if policy == "compact" and len(history) > 2:
        old, recent = history[:-2], history[-2:]
        history = [Turn(role="user", content=compact_history(old)), *recent]
        report.compacted_turns = len(old)
        report.warnings.append(f"compacted {len(old)} old turns into a summary; details in them may be lost")
    while history and total() > available:
        history.pop(0)
        report.dropped_turns += 1
    # TRY CHANGING: pop(0) instead of pop(): the guard now drops the best-ranked source first and answers get worse.
    while sources and total() > available:
        report.dropped_sources.append(sources.pop().source_id)
    if total() > available:
        raise ContextOverflow(
            f"rules, examples and question alone need {fixed_tokens} tokens; {available} are available"
        )
    if report.dropped_turns:
        report.warnings.append(f"dropped the {report.dropped_turns} oldest history turns")
    if report.dropped_sources:
        report.warnings.append(
            f"dropped {len(report.dropped_sources)} lowest-ranked sources that did not fit"
        )
    report.prompt_tokens_after = total()
    return history, sources, report


def compact_history(turns: list[Turn]) -> str:
    """Extractive summary: the first sentence of each user turn plus every business code mentioned.

    Codes are kept verbatim because a summary that loses "AWB-9941-SDQ" makes the next question unanswerable.
    A production system would ask a small model for the summary and still append the codes in code.
    """
    asked = [split_sentences(t.content)[0] for t in turns if t.role == "user" and t.content.strip()]
    text = " ".join(t.content for t in turns)
    codes = sorted(
        {m.group(0).upper() for r in (TRACKING_RE, INVOICE_RE, CLIENT_RE) for m in r.finditer(text)}
    )
    summary = "Summary of the earlier conversation. The customer asked: " + " / ".join(asked)
    return summary + (f" Codes mentioned: {', '.join(codes)}." if codes else "")
