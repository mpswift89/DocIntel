"""Text -> unit vectors. `hash` runs offline; `sentence_transformers` is a real semantic model.

Role: map a question and the passage that answers it to nearby vectors.
Production failure mode: the index was built with one model and queries are embedded with another. Nothing crashes;
    the similarities are just noise. The index fingerprint in ingest.py exists to catch that.
Interview talking point: "Dense vectors capture meaning but blur identifiers: subword pieces make POL-CUS-07 and
    POL-CUS-17 near neighbours. So I pair them with BM25."

What `hash` is and is not: it hashes words, character trigrams and a small hand-written concept list into a fixed
number of buckets. The trigrams blur codes the way a subword tokenizer does, and the concept list stands in for
learned synonyms. It is good enough to study the mechanics; its scores say nothing about a real model.
"""

from __future__ import annotations

import hashlib
import importlib.util
import math
from collections import Counter
from collections.abc import Callable
from functools import lru_cache
from typing import Any, Protocol

import numpy as np

from app.config import EmbeddingCfg
from app.text import is_code, tokenize

# TRY CHANGING: empty this dict, then `make ingest && make eval`. Paraphrased questions ("my box arrived smashed")
# stop matching the policy wording ("damaged parcel"): that gap is what a learned embedding model closes.
CONCEPTS: dict[str, str] = {
    **dict.fromkeys(["parcel", "package", "box", "shipment", "delivery"], "PARCEL"),
    **dict.fromkeys(["damaged", "damage", "broken", "smashed", "crushed", "cracked"], "DAMAGE"),
    **dict.fromkeys(["claim", "complain", "complaint", "compensation", "reimburse"], "CLAIM"),
    **dict.fromkeys(["lost", "missing", "disappeared", "vanished"], "LOST"),
    **dict.fromkeys(["deadline", "within", "late", "long", "time", "day", "soon"], "TIME"),
    **dict.fromkeys(["fee", "cost", "charge", "price", "surcharge", "expensive", "pay"], "COST"),
    **dict.fromkeys(["duty", "tax", "import", "customs", "aduana"], "DUTY"),
    **dict.fromkeys(["battery", "lithium", "charger", "powerbank", "power"], "BATTERY"),
    **dict.fromkeys(["medicine", "prescription", "pill", "drug", "medication"], "MEDICINE"),
    **dict.fromkeys(["perfume", "liquid", "cologne", "fragrance"], "LIQUID"),
    **dict.fromkeys(["instalment", "installment", "plan", "split", "part", "partial"], "INSTALMENT"),
    **dict.fromkeys(
        ["vacation", "travelling", "traveling", "away", "holiday", "holding", "keep"], "VACATION"
    ),
    **dict.fromkeys(
        ["friend", "neighbour", "neighbor", "someone", "person", "third", "else"], "OTHER_PERSON"
    ),
    **dict.fromkeys(["collect", "collecting", "pick", "pickup"], "COLLECT"),
}

WORD_WEIGHT, TRIGRAM_WEIGHT, CONCEPT_WEIGHT = 1.0, 0.35, 0.9


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> np.ndarray: ...


class HashEmbedder:
    def __init__(self, dim: int) -> None:
        self.dim = dim
        self.name = f"hash-{dim}"

    def embed(self, texts: list[str]) -> np.ndarray:
        matrix = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for feature, weight in self._features(text).items():
                bucket, sign = _bucket(feature, self.dim)
                # The random sign makes collisions cancel out on average instead of always adding up.
                matrix[row, bucket] += sign * weight
        return _unit(matrix)

    @staticmethod
    def _features(text: str) -> dict[str, float]:
        weights: dict[str, float] = {}
        for token, count in Counter(tokenize(text)).items():
            tf = 1 + math.log(count)  # sublinear: the tenth repetition of a word says little
            padded = f"#{token}#"
            trigrams = [padded[i : i + 3] for i in range(len(padded) - 2)]
            if is_code(token):
                # No whole-word feature for codes: a subword model never sees "pol-cus-07" as one unit either.
                # TRY CHANGING: add `weights[f"w:{token}"] = 2 * tf` here. vector_only then finds exact codes, i.e. you
                # turned the dense retriever into a lexical one.
                pass
            else:
                weights[f"w:{token}"] = WORD_WEIGHT * tf
                if token in CONCEPTS:
                    key = f"c:{CONCEPTS[token]}"
                    weights[key] = weights.get(key, 0.0) + CONCEPT_WEIGHT * tf
            for gram in trigrams:
                weights[f"t:{gram}"] = weights.get(f"t:{gram}", 0.0) + TRIGRAM_WEIGHT * tf / math.sqrt(
                    len(trigrams)
                )
        return weights


class SentenceTransformerEmbedder:
    def __init__(self, model_name: str) -> None:
        from sentence_transformers import SentenceTransformer

        self.name = model_name
        self._model = load_model(SentenceTransformer, model_name)

    def embed(self, texts: list[str]) -> np.ndarray:
        vectors = self._model.encode(texts, convert_to_numpy=True, show_progress_bar=False)
        return _unit(np.asarray(vectors, dtype=np.float32))


def load_model(kind: Callable[..., Any], name: str) -> Any:
    """From the local cache when possible, so that a start needs no internet; the first use downloads the model."""
    try:
        return kind(name, local_files_only=True)
    except OSError:
        return kind(name)


def make_embedder(cfg: EmbeddingCfg) -> Embedder:
    return _cached_embedder(cfg.backend, cfg.dim, cfg.model)


@lru_cache(maxsize=4)
def _cached_embedder(backend: str, dim: int, model: str) -> Embedder:
    installed = importlib.util.find_spec("sentence_transformers") is not None
    if backend == "sentence_transformers" and not installed:
        raise RuntimeError(
            "rag.embedding.backend is sentence_transformers but the package is missing. "
            "Run `make setup-semantic`, or use backend: hash."
        )
    if backend == "sentence_transformers" or (backend == "auto" and installed):
        return SentenceTransformerEmbedder(model)
    return HashEmbedder(dim)


@lru_cache(maxsize=65536)
def _bucket(feature: str, dim: int) -> tuple[int, int]:
    # Not Python's hash(): it is salted per process, so a saved index would not match the next run's queries.
    digest = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=8).digest(), "big")
    return (digest >> 1) % dim, 1 if digest & 1 else -1


def _unit(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms == 0, 1, norms)
