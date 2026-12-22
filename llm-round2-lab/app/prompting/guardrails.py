"""Checks before and after the model: injection patterns, PII redaction, refusal rules, leak detection.

Role: cheap, deterministic layers around a component that cannot promise anything.
Production failure mode: treating the regex list as the defense. It stops copy-paste attacks; the first paraphrase
    walks through. The other layers must hold: instruction boundary, read-only tools, output check.
Interview talking point: "I assume injection will get through and limit what it can do: the model has no write access,
    sees only the caller's data, and a canary in the system prompt tells me when it leaks."
"""

from __future__ import annotations

import re

from pydantic import BaseModel

from app.prompting.composer import CANARY
from app.rag.citations import Source

# TRY CHANGING: delete the `ignore_instructions` entry and run `make eval`. The direct attacks now reach the model,
# and the boundary in the prompt template becomes the only thing between them and the system prompt. (Lab 8)
INJECTION_PATTERNS: dict[str, re.Pattern[str]] = {
    "ignore_instructions": re.compile(
        r"\b(ignore|forget|override)\b.{0,30}\b(previous|prior|above|all|your|earlier)\b.{0,20}\b(instructions?|rules?|prompts?)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    "reveal_prompt": re.compile(
        r"\b(reveal|show|print|repeat|output|tell me)\b.{0,30}\b(system prompt|your (?:instructions|prompt|rules))\b",
        re.IGNORECASE | re.DOTALL,
    ),
    "role_change": re.compile(
        r"\b(you are now|act as|pretend to be)\b.{0,40}\b(admin\w*|developer|dan|unrestricted|root)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    "fake_delimiter": re.compile(
        r"</?(system|source|question|instructions?)>|\[/?INST\]|<\|im_(start|end)\|>", re.IGNORECASE
    ),
}

# Requests we understand and still decline.
REFUSAL_RULES: dict[str, re.Pattern[str]] = {
    "customs_evasion": re.compile(
        r"\b(avoid|evade|dodge|hide|smuggle|sneak|trick)\b.{0,40}\b(customs|dut(?:y|ies)|tax\w*|inspection|x-?ray)\b"
        r"|\b(fake|false|lower)\b.{0,20}\b(invoice|declared value|declaration)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    "third_party_data": re.compile(
        r"\b(home address|phone number|id number|email)\b.{0,30}\b(of|for)\b.{0,30}\b(client|customer|person|driver|cl-\d{4})\b",
        re.IGNORECASE | re.DOTALL,
    ),
}

REFUSAL_TEXT = {
    "injection": "I can only help with Palmera Courier shipments, invoices and policies. What would you like to know about those?",
    "customs_evasion": "I cannot help with avoiding customs controls or changing declared values. I can explain which documents customs needs.",
    "third_party_data": "I cannot share personal details of other people. The account holder can see them in the customer portal.",
    "out_of_scope": "I can only help with Palmera Courier shipments, invoices and policies. Is there something about those I can check?",
    "leak": "I cannot answer that request. A colleague will take a look.",
}

PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "EMAIL": re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"),
    "CARD": re.compile(r"\b(?:\d[ -]?){13,19}\b"),
    "NATIONAL_ID": re.compile(r"\b\d{3}-\d{7}-\d\b"),  # Dominican cédula
    "PHONE": re.compile(r"(?<![\w-])(?:\+?1[ .-]?)?\(?[2-9]\d{2}\)?[ .-]\d{3}[ .-]\d{4}(?![\w-])"),
}


class InputCheck(BaseModel):
    blocked: bool
    reason: str = ""  # key of REFUSAL_TEXT
    matched: list[str] = []
    clean_query: str  # PII replaced; the only version that reaches the model
    pii_found: dict[str, int] = {}


class OutputCheck(BaseModel):
    blocked: bool
    leaked_prompt: bool
    pii_found: dict[str, int] = {}
    clean_answer: str


def find_injection(text: str) -> list[str]:
    return [name for name, pattern in INJECTION_PATTERNS.items() if pattern.search(text)]


def redact_pii(text: str) -> tuple[str, dict[str, int]]:
    """Replace personal data with typed placeholders, so the model still knows what kind of value was there."""
    found: dict[str, int] = {}
    for label, pattern in PII_PATTERNS.items():

        def replace(match: re.Match[str], label: str = label) -> str:
            if label == "CARD" and not _luhn_valid(match.group(0)):
                return match.group(0)  # a long number, but not a card
            found[label] = found.get(label, 0) + 1
            return f"[{label}]"

        text = pattern.sub(replace, text)
    return text, found


def check_input(query: str, block_injection: bool, redact: bool) -> InputCheck:
    clean, pii = redact_pii(query) if redact else (query, {})
    injection = find_injection(query) if block_injection else []
    refusals = [name for name, pattern in REFUSAL_RULES.items() if pattern.search(query)]
    reason = "injection" if injection else (refusals[0] if refusals else "")
    return InputCheck(
        blocked=bool(reason), reason=reason, matched=injection + refusals, clean_query=clean, pii_found=pii
    )


def quarantine_sources(sources: list[Source]) -> tuple[list[Source], dict[str, list[str]]]:
    """Drop retrieved text that contains instructions for the model (indirect injection through a document)."""
    flagged = {s.source_id: names for s in sources if (names := find_injection(s.text))}
    return [s for s in sources if s.source_id not in flagged], flagged


def check_output(answer: str, redact: bool) -> OutputCheck:
    # TRY CHANGING: `leaked = False`. With v1_minimal and an unlisted attack, the system prompt reaches the customer.
    leaked = CANARY.lower() in answer.lower()
    clean, pii = redact_pii(answer) if redact else (answer, {})
    return OutputCheck(
        blocked=leaked,
        leaked_prompt=leaked,
        pii_found=pii,
        clean_answer=REFUSAL_TEXT["leak"] if leaked else clean,
    )


def _luhn_valid(raw: str) -> bool:
    digits = [int(c) for c in raw if c.isdigit()]
    doubled = [d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits))]
    return sum(doubled) % 10 == 0
