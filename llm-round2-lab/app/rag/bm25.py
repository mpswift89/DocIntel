"""BM25 from scratch: an inverted index and one scoring formula.

Role: exact-term retrieval. Rare tokens such as UN3481 or POL-CUS-07 dominate the score through their IDF.
Production failure mode: vocabulary mismatch. "smashed box" shares no term with "damaged parcel", so BM25 returns
    nothing useful while looking perfectly healthy on keyword queries.
Interview talking point: "BM25 is TF-IDF with two corrections: k1 saturates repeated terms, b normalizes length."
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict

from app.text import tokenize


class BM25:
    def __init__(self, texts: list[str], k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.size = len(texts)
        self.lengths: list[int] = []
        self.postings: dict[str, dict[int, int]] = defaultdict(dict)  # term -> {chunk index: term frequency}
        for index, text in enumerate(texts):
            counts = Counter(tokenize(text))
            self.lengths.append(sum(counts.values()))
            for term, frequency in counts.items():
                self.postings[term][index] = frequency
        self.average_length = sum(self.lengths) / self.size if self.size else 0.0

    def idf(self, term: str) -> float:
        containing = len(self.postings.get(term, ()))
        return math.log(1 + (self.size - containing + 0.5) / (containing + 0.5))

    def scores(self, query: str) -> dict[int, float]:
        """Chunk index -> score, only for chunks that share at least one term with the query."""
        totals: dict[int, float] = defaultdict(float)
        for term in set(tokenize(query)):
            idf = self.idf(term)
            for index, frequency in self.postings.get(term, {}).items():
                # TRY CHANGING: k1=0 in configs/default.yaml ignores repetition completely; k1=10 lets a chunk win by
                # repeating one word. b=0 stops penalizing long chunks.
                length_penalty = 1 - self.b + self.b * self.lengths[index] / self.average_length
                totals[index] += idf * frequency * (self.k1 + 1) / (frequency + self.k1 * length_penalty)
        return dict(totals)
