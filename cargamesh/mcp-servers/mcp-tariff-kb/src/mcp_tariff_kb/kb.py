"""Hybrid retrieval over the tariff knowledge base.

Two corpora:
* categories - one document per tariff category (names EN/ES, HS code, keywords, restriction notes)
* policies   - markdown policy documents (data/seed/tariff_kb/*.md)

Retrieval = BM25 (lexical, phrase-aware) + dense vectors (BaseVectorStore) fused with Reciprocal Rank
Fusion. Classification confidence is derived from lexical evidence strength and the margin over the
runner-up, so vague descriptions ("gift", "misc item") come back low-confidence and get routed to a
human instead of being silently mis-classified.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from cargamesh_common.domain import TariffRuleSet
from cargamesh_common.text import BM25, words
from cargamesh_common.vector import BaseEmbedder, BaseVectorStore, VectorDoc

CAT_COLLECTION = "tariff_categories"
POLICY_COLLECTION = "tariff_policies"
RRF_K = 60


def _frontmatter(text: str) -> tuple[dict[str, str], str]:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, m.group(2)


class TariffKB:
    def __init__(self, rules: TariffRuleSet, store: BaseVectorStore, embedder: BaseEmbedder, policy_dir: Path):
        self.rules = rules
        self.store = store
        self.embedder = embedder
        self.policy_dir = policy_dir
        self.cat_bm25 = BM25()
        self.policy_bm25 = BM25()
        self.policies: dict[str, dict[str, str]] = {}
        self.ready = False

    def category_text(self, cid: str) -> str:
        c = self.rules.categories[cid]
        return " ".join([c.name_en, c.name_es, *c.keywords, *c.keywords])  # keywords weighted x2

    async def build(self) -> dict[str, int]:
        cats = [cid for cid in self.rules.categories if cid != "general"]
        for cid in cats:
            self.cat_bm25.add(cid, self.category_text(cid))
        vectors = await self.embedder.embed([self.category_text(cid) for cid in cats])
        await self.store.upsert(
            CAT_COLLECTION,
            [VectorDoc(id=cid, text=self.category_text(cid), metadata={"hs_code": self.rules.categories[cid].hs_code},
                       embedding=v) for cid, v in zip(cats, vectors, strict=True)],
        )
        docs = []
        for path in sorted(self.policy_dir.glob("*.md")):
            meta, body = _frontmatter(path.read_text("utf-8"))
            pid = meta.get("id", path.stem)
            self.policies[pid] = {"id": pid, "title": meta.get("title", path.stem), "body": body.strip(),
                                  "tags": meta.get("tags", "")}
            self.policy_bm25.add(pid, f"{meta.get('title', '')} {meta.get('tags', '')} {body}")
            docs.append((pid, f"{meta.get('title', '')}\n{body}"))
        if docs:
            pvecs = await self.embedder.embed([t for _, t in docs])
            await self.store.upsert(
                POLICY_COLLECTION,
                [VectorDoc(id=pid, text=t[:2000], metadata={"title": self.policies[pid]["title"]}, embedding=v)
                 for (pid, t), v in zip(docs, pvecs, strict=True)],
            )
        self.ready = True
        return {"categories": len(cats), "policies": len(docs)}

    async def _hybrid(self, bm25: BM25, collection: str, query: str, k: int) -> list[dict[str, Any]]:
        lexical = bm25.score(query)
        lex_rank = sorted(lexical, key=lexical.get, reverse=True)
        qvec = (await self.embedder.embed([query]))[0]
        dense_hits = await self.store.query(collection, qvec, k=max(k, 10))
        dense = {h.id: h.score for h in dense_hits}
        dense_rank = [h.id for h in dense_hits]
        fused: dict[str, float] = {}
        for rank, doc_id in enumerate(lex_rank):
            fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (RRF_K + rank + 1)
        for rank, doc_id in enumerate(dense_rank):
            fused[doc_id] = fused.get(doc_id, 0.0) + 0.7 / (RRF_K + rank + 1)  # lexical is the stronger signal here
        ranked = sorted(fused, key=fused.get, reverse=True)[:k]
        return [{"id": d, "rrf": round(fused[d], 5), "bm25": round(lexical.get(d, 0.0), 3),
                 "dense": round(dense.get(d, 0.0), 3), "matched": bm25.matched_terms(d, query)} for d in ranked]

    async def classify(self, description: str, k: int = 5) -> list[dict[str, Any]]:
        hits = await self._hybrid(self.cat_bm25, CAT_COLLECTION, description, k)
        bm = sorted((h["bm25"] for h in hits), reverse=True)
        b1, b2 = (bm + [0.0, 0.0])[:2]
        content_words = len(words(description)) or 1
        out = []
        for i, h in enumerate(hits):
            c = self.rules.categories[h["id"]]
            if h["bm25"] <= 0:
                conf = round(min(0.35, max(0.0, h["dense"]) * 0.5), 3)  # dense-only evidence is weak
            else:
                own = h["bm25"]
                runner = b2 if own == b1 else b1
                margin = max(0.0, (own - runner) / own) if own else 0.0
                strength = min(1.0, own / 4.0)
                coverage = min(1.0, len([m for m in h["matched"] if "_" not in m]) / min(content_words, 3))
                conf = round(0.30 + 0.30 * margin + 0.25 * strength + 0.15 * coverage, 3)
                if i > 0:
                    conf = min(conf, 0.5)
            out.append({
                "category": c.id, "name": c.name_en, "name_es": c.name_es, "hs_code": c.hs_code,
                "arancel": c.arancel, "isc": c.isc, "itbis_exempt": c.itbis_exempt,
                "restriction": c.restriction.value, "restriction_note": c.restriction_note,
                "confidence": conf, "matched": h["matched"], "scores": {"rrf": h["rrf"], "bm25": h["bm25"], "dense": h["dense"]},
            })
        if not out or out[0]["confidence"] < 0.2:
            g = self.rules.categories["general"]
            out.insert(0, {"category": "general", "name": g.name_en, "name_es": g.name_es, "hs_code": g.hs_code,
                           "arancel": g.arancel, "isc": g.isc, "itbis_exempt": g.itbis_exempt, "restriction": "none",
                           "restriction_note": "", "confidence": 0.2, "matched": [], "scores": {}})
        return out

    async def search_policies(self, query: str, k: int = 3) -> list[dict[str, Any]]:
        hits = await self._hybrid(self.policy_bm25, POLICY_COLLECTION, query, k)
        out = []
        for h in hits:
            p = self.policies[h["id"]]
            out.append({"id": p["id"], "title": p["title"], "text": p["body"][:1500], "matched": h["matched"],
                        "scores": {"rrf": h["rrf"], "bm25": h["bm25"], "dense": h["dense"]}})
        return out
