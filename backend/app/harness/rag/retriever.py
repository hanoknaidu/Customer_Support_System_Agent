"""Hybrid policy retrieval: pgvector similarity + BM25, merged with reciprocal rank fusion.

docs/AGENT_DESIGN.md §7.3. Flow: embed the query -> top N from each method -> fuse -> at most 2
chunks per article -> top k, each article's Summary attached once.

* Vector search fails, or the KB was never ingested -> BM25 only, and ``mode`` says so.
* Neither method clears its relevance threshold -> no results (the agent says it cannot confirm).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import get_logger
from app.harness.rag.embeddings import Embedder, embed_query
from app.harness.rag.knowledge_base import KnowledgeBase
from app.models.kb import KbChunk

log = get_logger(__name__)
RRF_K = 60


@dataclass
class PolicyHit:
    policy_id: str
    title: str
    category: str
    section: str
    text: str
    score: float
    agent_reference_only: bool
    summary: str | None = None


@dataclass
class SearchResult:
    hits: list[PolicyHit]
    mode: str  # hybrid | bm25 | bm25_fallback | bm25_not_ingested | no_match
    best_similarity: float | None = None
    best_bm25: float | None = None


@dataclass
class _Cand:
    policy_id: str
    title: str
    category: str
    section: str
    text: str
    agent_reference_only: bool


def rrf(*ranked: list[tuple[str, str]]) -> dict[tuple[str, str], float]:
    """Reciprocal rank fusion over lists of (policy_id, section) keys, best first."""
    scores: dict[tuple[str, str], float] = defaultdict(float)
    for lst in ranked:
        for i, key in enumerate(lst):
            scores[key] += 1.0 / (RRF_K + i + 1)
    return dict(scores)


class HybridRetriever:
    def __init__(self, kb: KnowledgeBase, settings: Settings, *, embedder: Embedder | None = None,
                 session_factory: async_sessionmaker[AsyncSession] | None = None) -> None:
        self.kb, self.s, self.embedder, self.sf = kb, settings, embedder, session_factory

    async def _vector(self, query: str, category: str | None, n: int) -> list[tuple[_Cand, float]]:
        assert self.embedder is not None and self.sf is not None
        vec = await embed_query(self.embedder, query)
        dist = KbChunk.embedding.cosine_distance(vec)
        stmt = (sa.select(KbChunk.policy_id, KbChunk.title, KbChunk.category, KbChunk.section, KbChunk.text,
                          KbChunk.agent_reference_only, dist.label("dist"))
                .where(KbChunk.embedding_model == self.embedder.model_name).order_by(dist).limit(n))
        if category:
            stmt = stmt.where(KbChunk.category == category)
        async with self.sf() as s:
            rows = (await s.execute(stmt)).all()
        return [(_Cand(r.policy_id, r.title, r.category, r.section, r.text, r.agent_reference_only),
                 1.0 - float(r.dist)) for r in rows]

    async def search(self, query: str, top_k: int = 5, category: str | None = None) -> SearchResult:
        n = self.s.kb_candidates
        bm = self.kb.search(query, top_k=n, category=category)
        cands: dict[tuple[str, str], _Cand] = {
            (h.article.policy_id, h.section): _Cand(h.article.policy_id, h.article.title, h.article.category,
                                                    h.section, h.text, h.article.agent_reference_only) for h in bm}
        bm_keys = [(h.article.policy_id, h.section) for h in bm]
        best_bm25 = bm[0].score if bm else None

        vec_keys: list[tuple[str, str]] = []
        best_sim: float | None = None
        if self.embedder is None or self.sf is None:
            mode = "bm25"
        else:
            try:
                vec = await self._vector(query, category, n)
            except Exception as exc:  # noqa: BLE001 - retrieval degrades to BM25, never fails the tool
                log.warning("kb_vector_search_failed", error=type(exc).__name__)
                vec, mode = [], "bm25_fallback"
            else:
                mode = "hybrid" if vec else "bm25_not_ingested"
            for c, _sim in vec:
                key = (c.policy_id, c.section)
                cands.setdefault(key, c)
                vec_keys.append(key)
            best_sim = vec[0][1] if vec else None

        if best_sim is not None:  # vectors available: gate on semantic similarity (BM25 is noisy here)
            relevant = best_sim >= self.s.kb_min_similarity
        else:
            relevant = best_bm25 is not None and best_bm25 >= self.s.kb_min_bm25_score
        if not relevant:
            return SearchResult([], "no_match", best_sim, best_bm25)

        fused = rrf(vec_keys, bm_keys) if vec_keys else {k: 1.0 / (RRF_K + i + 1) for i, k in enumerate(bm_keys)}
        hits: list[PolicyHit] = []
        per_article: dict[str, int] = defaultdict(int)
        for key in sorted(fused, key=fused.get, reverse=True):
            c = cands[key]
            if per_article[c.policy_id] >= 2:
                continue
            per_article[c.policy_id] += 1
            hits.append(PolicyHit(c.policy_id, c.title, c.category, c.section, c.text, round(fused[key], 5),
                                  c.agent_reference_only))
            if len(hits) >= top_k:
                break
        self._attach_summaries(hits)
        return SearchResult(hits, mode, best_sim, best_bm25)

    def _attach_summaries(self, hits: list[PolicyHit]) -> None:
        """Each article's Summary holds its core rule; attach it once if no hit is that Summary."""
        have = {h.policy_id for h in hits if h.section == "Summary"}
        for h in hits:
            if h.policy_id in have:
                continue
            have.add(h.policy_id)
            summary = next((c.text for c in self.kb.chunks
                            if c.article.policy_id == h.policy_id and c.section == "Summary"), None)
            h.summary = summary
