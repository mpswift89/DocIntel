"""Tokenisation, accent folding and BM25 used by hybrid retrieval (EN + ES)."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter

STOPWORDS = {
    "a", "an", "and", "the", "of", "for", "with", "in", "on", "to", "by", "or", "at", "from", "is", "it",
    "x", "pack", "set", "new", "size", "color", "black", "white", "blue", "red", "men", "mens", "women",
    "womens", "kids", "unisex", "pcs", "pc", "count", "oz", "lb", "lbs", "inch", "cm", "mm",
    "personal", "care", "goods", "general", "merchandise", "accessories", "consumer", "paquete", "package",
    "de", "la", "el", "los", "las", "y", "para", "con", "en", "un", "una", "del", "por", "item", "qty",
}
_WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in text if not unicodedata.combining(ch)).lower()


def words(text: str) -> list[str]:
    return [w for w in _WORD.findall(fold(text)) if w not in STOPWORDS and not w.isdigit()]


def tokens(text: str) -> list[str]:
    """Unigrams plus adjacent bigrams (so 'apple watch' and 'power bank' match as phrases)."""
    ws = words(text)
    out = list(ws)
    out += [f"{a}_{b}" for a, b in zip(ws, ws[1:], strict=False)]
    # light singularisation for plural English nouns
    out += [w[:-1] for w in ws if len(w) > 4 and w.endswith("s") and not w.endswith("ss")]
    return out


class BM25:
    def __init__(self, k1: float = 1.2, b: float = 0.6) -> None:
        self.k1, self.b = k1, b
        self.docs: dict[str, Counter[str]] = {}
        self.lengths: dict[str, int] = {}
        self.df: Counter[str] = Counter()

    def add(self, doc_id: str, text: str) -> None:
        toks = tokens(text)
        tf = Counter(toks)
        self.docs[doc_id] = tf
        self.lengths[doc_id] = len(toks)
        self.df.update(tf.keys())

    @property
    def avgdl(self) -> float:
        return (sum(self.lengths.values()) / len(self.lengths)) if self.lengths else 1.0

    def idf(self, term: str) -> float:
        n = len(self.docs)
        df = self.df.get(term, 0)
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    def score(self, query: str) -> dict[str, float]:
        q = set(tokens(query))
        scores: dict[str, float] = {}
        avgdl = self.avgdl
        for doc_id, tf in self.docs.items():
            s = 0.0
            dl = self.lengths[doc_id]
            for term in q:
                f = tf.get(term, 0)
                if not f:
                    continue
                weight = 1.6 if "_" in term else 1.0  # phrase matches are stronger evidence
                s += weight * self.idf(term) * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / avgdl))
            if s > 0:
                scores[doc_id] = s
        return scores

    def matched_terms(self, doc_id: str, query: str) -> list[str]:
        tf = self.docs.get(doc_id, Counter())
        return sorted({t for t in tokens(query) if t in tf})
