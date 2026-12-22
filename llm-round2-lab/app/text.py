"""Shared text primitives: lexical tokenizer, sentence splitter, token estimator, business-code patterns.

Role: BM25, the lexical reranker, grounding checks and the mock model all agree on what a "word" is.
Production failure mode: the tokenizer splits `POL-CUS-07` into `pol cus 07`; every customs policy now matches
    every customs-policy query and exact-code search quietly degrades.
Interview talking point: "BM25 quality is mostly tokenizer quality. I check how it treats identifiers first."
"""

from __future__ import annotations

import re

# Business identifiers. Anchored with \b and matched case-insensitively because customers type lowercase.
TRACKING_RE = re.compile(r"\bAWB[- ]?(\d{4})[- ]?([A-Z]{3})\b", re.IGNORECASE)
INVOICE_RE = re.compile(r"\bINV[- ]?(\d{4})[- ]?(\d{4})\b", re.IGNORECASE)
CLIENT_RE = re.compile(r"\bCL[- ]?(\d{4})\b", re.IGNORECASE)

_WORD_RE = re.compile(r"[a-z0-9]+(?:[-.][a-z0-9]+)*")
_CODE_RE = re.compile(r"^[a-z]{2,}(?=[a-z0-9-]*\d)[a-z0-9-]+$")  # starts with 2+ letters and contains a digit
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")

STOPWORDS = frozenset(
    "a an and are as at be been but by can could do does for from had has have how i if in into is it its me my "
    "of on or our s should so t than that the their them then there these they this to us was we were what when "
    "where which who why will with would you your please tell about any am did just need want get m ve ll re don t".split()
)


def is_code(token: str) -> bool:
    """True for identifiers such as `pol-cus-07`, `awb-9941-sdq` or `un3481`."""
    return bool(_CODE_RE.match(token))


def stem(word: str) -> str:
    """Plural-only stemmer: enough to match `invoices` with `invoice`, small enough to reason about."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def tokenize(text: str, drop_stopwords: bool = True) -> list[str]:
    tokens: list[str] = []
    for raw in _WORD_RE.findall(text.lower().replace("’", "'")):
        # TRY CHANGING: replace `if is_code(raw):` with `if False:` so codes split on "-". BM25 loses its main
        # advantage: POL-CUS-07 and POL-CUS-17 now share two of three tokens. (make ingest && make eval)
        if is_code(raw):
            tokens.append(raw)
            continue
        for part in re.split(r"[-]|\.(?!\d)", raw):
            if part and not (drop_stopwords and part in STOPWORDS):
                tokens.append(stem(part))
    return tokens


def split_sentences(text: str) -> list[str]:
    """Split prose into sentences; list items and table rows count as one sentence each."""
    sentences: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or re.fullmatch(r"[|\s:-]+", line):  # blank line or a table's |---|---| rule
            continue
        if line.startswith(("|", "- ", "* ", "#")):
            sentences.append(line)
        else:
            sentences.extend(s.strip() for s in _SENTENCE_RE.split(line) if s.strip())
    return sentences


_TOKEN_PIECE_RE = re.compile(r"[A-Za-z]+|\d|[^\sA-Za-z\d]")


def count_tokens(text: str) -> int:
    """Deterministic offline token estimate: ~5 letters per piece, one per digit and per punctuation mark.

    Every model has its own tokenizer, so this is an estimate used for budgeting *before* the call. The trace
    shows it next to the provider's own `prompt_tokens`, which is the number you are billed for.
    """
    return sum(max(1, (len(p) + 4) // 5) if p.isalpha() else 1 for p in _TOKEN_PIECE_RE.findall(text))


def normalize(text: str) -> str:
    """Casefold and collapse whitespace/markdown so fact checks ignore formatting."""
    return re.sub(r"\s+", " ", re.sub(r"[*_`|]", " ", text.casefold())).strip()
