"""BaseVectorStore + embedders.

* local    : in-process cosine store (optionally persisted to JSON) + deterministic hashing embedder
             (or Ollama embeddings when OLLAMA_EMBED_MODEL is set). Zero cloud spend.
* bigquery : BigQuery table with an ARRAY<FLOAT64> embedding column queried with VECTOR_SEARCH,
             embeddings from Vertex AI (text-embedding-005).
"""

from __future__ import annotations

import hashlib
import json
import math
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from ..settings import Settings, get_settings
from ..text import fold, words


class VectorDoc(BaseModel):
    id: str
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    embedding: list[float] | None = None


class VectorHit(BaseModel):
    id: str
    score: float
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)


# ----------------------------------------------------------------------------- embedders


class BaseEmbedder(ABC):
    name: str
    dim: int

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


def _l2(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class HashingEmbedder(BaseEmbedder):
    """Deterministic feature-hashing embedder over words + char trigrams (no model download)."""

    name = "hashing-v1"

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        ws = words(text)
        feats: list[tuple[str, float]] = [(f"w:{w}", 1.0) for w in ws]
        for w in ws:
            padded = f"#{w}#"
            feats += [(f"c:{padded[i:i + 3]}", 0.35) for i in range(len(padded) - 2)]
        for feat, weight in feats:
            h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "big")
            vec[h % self.dim] += weight if (h >> 63) & 1 else -weight
        return _l2(vec)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(fold(t)) for t in texts]


class OllamaEmbedder(BaseEmbedder):
    def __init__(self, url: str, model: str, timeout: float = 60.0) -> None:
        self.url, self.model, self.name, self.dim = url.rstrip("/"), model, f"ollama:{model}", 0
        self.timeout = timeout

    async def embed(self, texts: list[str]) -> list[list[float]]:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(f"{self.url}/api/embed", json={"model": self.model, "input": texts})
            resp.raise_for_status()
            vectors = resp.json()["embeddings"]
        self.dim = len(vectors[0]) if vectors else 0
        return [_l2(v) for v in vectors]


class VertexEmbedder(BaseEmbedder):
    def __init__(self, project: str, region: str, model: str) -> None:
        from google import genai  # lazy

        self._client = genai.Client(vertexai=True, project=project, location=region)
        self.model, self.name, self.dim = model, f"vertex:{model}", 768

    async def embed(self, texts: list[str]) -> list[list[float]]:
        resp = await self._client.aio.models.embed_content(model=self.model, contents=texts)
        return [_l2(list(e.values)) for e in resp.embeddings]


def build_embedder(settings: Settings | None = None) -> BaseEmbedder:
    settings = settings or get_settings()
    if settings.vector_backend == "bigquery":
        return VertexEmbedder(settings.gcp_project, settings.gcp_region, settings.vertex_embed_model)
    if settings.ollama_embed_model:
        return OllamaEmbedder(settings.ollama_url, settings.ollama_embed_model)
    return HashingEmbedder()


# ----------------------------------------------------------------------------- stores


class BaseVectorStore(ABC):
    @abstractmethod
    async def upsert(self, collection: str, docs: list[VectorDoc]) -> int: ...

    @abstractmethod
    async def query(
        self, collection: str, embedding: list[float], k: int = 5, where: dict[str, Any] | None = None
    ) -> list[VectorHit]: ...

    @abstractmethod
    async def count(self, collection: str) -> int: ...


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


class LocalVectorStore(BaseVectorStore):
    def __init__(self, persist_dir: Path | None = None) -> None:
        self._data: dict[str, dict[str, VectorDoc]] = {}
        self._persist_dir = persist_dir

    def _path(self, collection: str) -> Path | None:
        return self._persist_dir / f"{collection}.vectors.json" if self._persist_dir else None

    async def upsert(self, collection: str, docs: list[VectorDoc]) -> int:
        bucket = self._data.setdefault(collection, {})
        for doc in docs:
            if doc.embedding is None:
                raise ValueError(f"doc {doc.id} has no embedding")
            bucket[doc.id] = doc
        path = self._path(collection)
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps([d.model_dump() for d in bucket.values()]))
        return len(docs)

    async def query(
        self, collection: str, embedding: list[float], k: int = 5, where: dict[str, Any] | None = None
    ) -> list[VectorHit]:
        bucket = self._data.get(collection, {})
        hits = []
        for doc in bucket.values():
            if where and any(doc.metadata.get(key) != val for key, val in where.items()):
                continue
            hits.append(VectorHit(id=doc.id, score=cosine(embedding, doc.embedding or []), text=doc.text, metadata=doc.metadata))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]

    async def count(self, collection: str) -> int:
        return len(self._data.get(collection, {}))


class BigQueryVectorStore(BaseVectorStore):
    """Rows: id STRING, text STRING, metadata JSON, embedding ARRAY<FLOAT64>.

    Terraform creates the dataset/table; a VECTOR INDEX is created once the table holds enough rows
    (BigQuery requires >= 5000 rows for an IVF index, brute force is used below that)."""

    def __init__(self, project: str, dataset: str) -> None:
        from google.cloud import bigquery  # lazy

        self._bq = bigquery
        self._client = bigquery.Client(project=project)
        self._project, self._dataset = project, dataset

    def _table(self, collection: str) -> str:
        return f"`{self._project}.{self._dataset}.{collection}`"

    async def upsert(self, collection: str, docs: list[VectorDoc]) -> int:
        """Load into a staging table (load job, no streaming buffer), then MERGE by id."""
        import asyncio

        bq = self._bq
        rows = [
            {"id": d.id, "text": d.text, "metadata": json.dumps(d.metadata), "embedding": d.embedding} for d in docs
        ]
        staging = f"{self._project}.{self._dataset}._staging_{collection}"
        load_cfg = bq.LoadJobConfig(
            write_disposition="WRITE_TRUNCATE",
            schema=[
                bq.SchemaField("id", "STRING"),
                bq.SchemaField("text", "STRING"),
                bq.SchemaField("metadata", "STRING"),
                bq.SchemaField("embedding", "FLOAT64", mode="REPEATED"),
            ],
        )
        load = self._client.load_table_from_json(rows, staging, job_config=load_cfg)
        await asyncio.to_thread(load.result)
        sql = f"""
        MERGE {self._table(collection)} T
        USING `{staging}` S ON T.id = S.id
        WHEN MATCHED THEN UPDATE SET text = S.text, metadata = PARSE_JSON(S.metadata), embedding = S.embedding
        WHEN NOT MATCHED THEN INSERT (id, text, metadata, embedding)
          VALUES (S.id, S.text, PARSE_JSON(S.metadata), S.embedding)"""
        await asyncio.to_thread(self._client.query(sql).result)
        return len(docs)

    async def query(
        self, collection: str, embedding: list[float], k: int = 5, where: dict[str, Any] | None = None
    ) -> list[VectorHit]:
        import asyncio

        bq = self._bq
        sql = f"""
        SELECT base.id, base.text, TO_JSON_STRING(base.metadata) AS metadata, 1 - distance AS score
        FROM VECTOR_SEARCH(TABLE {self._table(collection)}, 'embedding',
                           (SELECT @q AS embedding), top_k => @k, distance_type => 'COSINE')
        ORDER BY score DESC"""
        cfg = bq.QueryJobConfig(
            query_parameters=[bq.ArrayQueryParameter("q", "FLOAT64", embedding), bq.ScalarQueryParameter("k", "INT64", k)]
        )
        rows = await asyncio.to_thread(lambda: list(self._client.query(sql, job_config=cfg).result()))
        hits = [VectorHit(id=r.id, text=r.text, metadata=json.loads(r.metadata or "{}"), score=float(r.score)) for r in rows]
        if where:
            hits = [h for h in hits if all(h.metadata.get(key) == val for key, val in where.items())]
        return hits

    async def count(self, collection: str) -> int:
        import asyncio

        rows = await asyncio.to_thread(
            lambda: list(self._client.query(f"SELECT COUNT(*) AS n FROM {self._table(collection)}").result())
        )
        return int(rows[0].n)


def build_vector_store(settings: Settings | None = None) -> BaseVectorStore:
    settings = settings or get_settings()
    if settings.vector_backend == "bigquery":
        return BigQueryVectorStore(settings.gcp_project, settings.bq_dataset)
    return LocalVectorStore(persist_dir=settings.runtime_dir / "vectors")
