"""RAG pipeline against real PostgreSQL + pgvector: ingestion idempotency, hybrid search, fallbacks.

Uses a deterministic hashing embedder (no model download) so the tests are offline and stable;
retrieval *quality* with the real model is measured by the benchmark in docs/AGENT_DESIGN.md §7.2.
"""

from __future__ import annotations

import hashlib
import math
import re

import pytest
import sqlalchemy as sa

from app.harness.rag.ingest import build_chunks, ingest
from app.harness.rag.knowledge_base import KnowledgeBase
from app.harness.rag.retriever import HybridRetriever, rrf
from app.main import _placeholders
from app.models.kb import EMBEDDING_DIM
from tests.conftest import ROOT, make_settings

pytestmark = pytest.mark.db


class HashEmbedder:
    """Bag-of-words hashed into EMBEDDING_DIM buckets, L2-normalized: similar wording -> similar vectors."""

    dim = EMBEDDING_DIM

    def __init__(self, model_name: str = "test/hash-embedder") -> None:
        self.model_name = model_name
        self.calls = 0

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for tok in re.findall(r"[a-z0-9]+", text.lower()):
            v[int(hashlib.md5(tok.encode()).hexdigest(), 16) % self.dim] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls += len(texts)
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


@pytest.fixture(scope="module")
def kb() -> KnowledgeBase:
    s = make_settings()
    return KnowledgeBase(ROOT / "_KB", _placeholders(s)).load()


@pytest.fixture
async def clean_chunks(engine):
    async with engine.begin() as conn:
        await conn.execute(sa.text("TRUNCATE kb_chunks"))
    yield
    async with engine.begin() as conn:
        await conn.execute(sa.text("TRUNCATE kb_chunks"))


def test_chunking_drops_link_lists_and_keeps_ids_unique(kb):
    rows = build_chunks(kb)
    assert len(rows) == 502 and len({r.chunk_id for r in rows}) == len(rows)
    assert not any(r.section == "Related" for r in rows)
    assert all(r.embedding_text.startswith(f"{r.title} | {r.section}\n") for r in rows)
    assert all("{{" not in r.text for r in rows)  # placeholders filled before embedding


async def test_ingestion_is_idempotent_and_incremental(engine, kb, clean_chunks):
    emb = HashEmbedder()
    first = await ingest(engine, kb, emb)
    assert (first.total, first.embedded, first.deleted) == (502, 502, 0)
    again = await ingest(engine, kb, emb)
    assert (again.embedded, again.unchanged, again.deleted) == (0, 502, 0)  # nothing written

    async with engine.begin() as conn:  # simulate an edited article and a removed one
        await conn.execute(sa.text("UPDATE kb_chunks SET content_hash='stale' WHERE chunk_id='REF-001:summary'"))
        await conn.execute(sa.text("INSERT INTO kb_chunks SELECT 'OLD-001:summary', 'OLD-001', title, category, "
                                   "section, text, agent_reference_only, content_hash, embedding_model, embedding, "
                                   "ingested_at FROM kb_chunks WHERE chunk_id='REF-001:summary'"))
    delta = await ingest(engine, kb, emb)
    assert (delta.embedded, delta.deleted) == (1, 1)

    other = await ingest(engine, kb, HashEmbedder("test/another-model"))  # new model -> full re-embed
    assert other.embedded == 502
    async with engine.connect() as conn:
        assert await conn.scalar(sa.text("SELECT count(DISTINCT embedding_model) FROM kb_chunks")) == 1


async def test_hybrid_search_fuses_vector_and_bm25(engine, kb, clean_chunks, app):
    emb = HashEmbedder()
    await ingest(engine, kb, emb)
    s = make_settings(kb_min_similarity=0.2)
    r = HybridRetriever(kb, s, embedder=emb, session_factory=app.state.container.session_factory)
    res = await r.search("my lamp arrived cracked")
    assert res.mode == "hybrid" and res.best_similarity is not None
    assert "DMG-001" in [h.policy_id for h in res.hits[:3]]
    per_article: dict[str, int] = {}
    for h in res.hits:
        per_article[h.policy_id] = per_article.get(h.policy_id, 0) + 1
    assert max(per_article.values()) <= 2 and len(res.hits) <= 5
    # each article's Summary is present once: as a hit or attached to its first hit
    for pid in per_article:
        hits = [h for h in res.hits if h.policy_id == pid]
        assert any(h.section == "Summary" for h in hits) or hits[0].summary

    filtered = await r.search("refund", category="refunds")
    assert filtered.hits and {h.category for h in filtered.hits} == {"refunds"}


async def test_irrelevant_query_returns_no_match(engine, kb, clean_chunks, app):
    emb = HashEmbedder()
    await ingest(engine, kb, emb)
    r = HybridRetriever(kb, make_settings(kb_min_similarity=0.99), embedder=emb,
                        session_factory=app.state.container.session_factory)
    res = await r.search("sourdough starter hydration ratio")
    assert res.mode == "no_match" and res.hits == []


async def test_not_ingested_and_vector_failure_fall_back_to_bm25(kb, clean_chunks, app):
    emb = HashEmbedder()
    r = HybridRetriever(kb, make_settings(), embedder=emb, session_factory=app.state.container.session_factory)
    res = await r.search("charged twice for one order")
    assert res.mode == "bm25_not_ingested" and "PAY-003" in [h.policy_id for h in res.hits]

    class Broken(HashEmbedder):
        def embed_query(self, text):
            raise RuntimeError("model crashed")

    broken = HybridRetriever(kb, make_settings(), embedder=Broken(), session_factory=app.state.container.session_factory)
    res = await broken.search("charged twice for one order")
    assert res.mode == "bm25_fallback" and "PAY-003" in [h.policy_id for h in res.hits]


async def test_kb_search_endpoint_reports_mode_and_no_match_note(client, auth):
    agent = auth.agent(1)
    ok = (await client.get("/kb/search", params={"q": "charged twice for one order"}, headers=agent)).json()
    assert ok["mode"] == "bm25" and ok["results"] and ok["note"] is None
    none = (await client.get("/kb/search", params={"q": "zzzz qqqq"}, headers=agent)).json()
    assert none["mode"] == "no_match" and none["results"] == [] and "Do not guess" in none["note"]


def test_rrf_rewards_agreement():
    scores = rrf([("A", "s"), ("B", "s")], [("B", "s"), ("C", "s")])
    assert max(scores, key=scores.get) == ("B", "s")
