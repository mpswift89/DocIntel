"""Inline citations and a post-generation grounding check.

Role: make every claim traceable to a source, and flag the claims that are not.
Production failure mode: the answer carries a real citation next to an invented number. Checking that the cited id
    exists is not enough; the number has to appear in that source.
Interview talking point: "Citations are a claim by the model. I verify them in code: the id must be one we supplied,
    and the figures must appear in the cited text."

Limits: word overlap cannot see negation ("is covered" vs "is not covered"). A production check adds an NLI model
or an LLM judge for the sentences that pass this one.
"""

from __future__ import annotations

import re

from pydantic import BaseModel

from app.text import split_sentences, tokenize


class Source(BaseModel):
    """Anything an answer may cite: a retrieved chunk or a tool result."""

    source_id: str
    text: str


class ClaimCheck(BaseModel):
    claim: str
    cited: list[str]
    support: float  # share of the claim's words found in its best source
    best_source: str | None
    missing_numbers: list[str]
    supported: bool


class GroundingReport(BaseModel):
    grounded: bool
    claims: list[ClaimCheck]
    unknown_citations: list[str]  # ids the model invented


CITATION_RE = re.compile(r"\[([a-zA-Z0-9][\w:/#.-]*)\]")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")

_COURTESY_RE = re.compile(
    r"^(thank|thanks|hello|hi\b|i understand|i'm sorry|i am sorry|sorry|please\b|if you|let (?:me|us) know|happy to|"
    r"i do not have|i don't have|you're welcome)",
    re.IGNORECASE,
)


def makes_no_claim(sentence: str) -> bool:
    """Questions and courtesy sentences have nothing to verify, unless they contain a figure."""
    # TRY CHANGING: drop the number test. "If you pay late, a fee of 5 percent applies" is then never checked.
    if _NUMBER_RE.search(sentence):
        return False
    return sentence.endswith("?") or bool(_COURTESY_RE.match(sentence))


def format_citation(source_id: str) -> str:
    return f"[{source_id}]"


def strip_citations(text: str) -> str:
    return re.sub(r"\s+([.,;!?])", r"\1", CITATION_RE.sub("", text)).replace("  ", " ").strip()


def check_grounding(answer: str, sources: list[Source], min_support: float) -> GroundingReport:
    by_id = {source.source_id: source for source in sources}
    claims: list[ClaimCheck] = []
    unknown: list[str] = []
    # Models write both "fact [id]." and "fact. [id]". Pull a trailing citation back into its sentence.
    joined = re.sub(r"([.!?])((?:\s*\[[^\]\s]+\])+)", r"\2\1", answer)
    for sentence in split_sentences(joined):
        cited = CITATION_RE.findall(sentence)
        unknown += [source_id for source_id in cited if source_id not in by_id]
        claim = strip_citations(sentence)
        words = set(tokenize(claim))
        if not words or makes_no_claim(claim):
            continue
        # A cited claim is checked against the sources it cites, not against whatever happens to match.
        pool = [by_id[source_id] for source_id in cited if source_id in by_id] or sources
        best, support, missing = _best_source(claim, words, pool)
        claims.append(
            ClaimCheck(
                claim=claim,
                cited=cited,
                support=round(support, 3),
                best_source=best,
                missing_numbers=missing,
                # TRY CHANGING: drop `and not missing`. "within 30 days" then passes against a source that says 15.
                supported=support >= min_support and not missing,
            )
        )
    grounded = not unknown and all(claim.supported for claim in claims)
    return GroundingReport(grounded=grounded, claims=claims, unknown_citations=sorted(set(unknown)))


def _best_source(claim: str, words: set[str], pool: list[Source]) -> tuple[str | None, float, list[str]]:
    numbers = set(_numbers(claim))
    best: tuple[str | None, float, list[str]] = (None, 0.0, sorted(numbers))
    for source in pool:
        support = len(words & set(tokenize(source.text))) / len(words)
        missing = sorted(numbers - set(_numbers(source.text)))
        if best[0] is None or (-len(missing), support) > (-len(best[2]), best[1]):
            best = (source.source_id, support, missing)
    return best


def _numbers(text: str) -> list[str]:
    return [n.replace(",", "") for n in _NUMBER_RE.findall(text)]
