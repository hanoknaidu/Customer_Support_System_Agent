"""KB ingestion: Markdown articles -> section chunks -> embeddings -> ``kb_chunks`` (pgvector).

Run once with ``python -m scripts.ingest_kb``; reruns are safe (docs/AGENT_DESIGN.md §7.1):

1. Load the articles (``KnowledgeBase`` already skips ``README.md`` and ``_eval/`` and fills
   placeholders such as ``{{STORE_NAME}}``).
2. Chunk at H2 headings, dropping the "Related" link lists, which carry no policy text.
3. Prefix each chunk with its article title and section, so it stands alone when retrieved.
4. Embed only new or changed chunks (content hash includes the embedding model).
5. Upsert and delete removed chunks in one transaction. An unchanged KB writes nothing.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.logging import get_logger
from app.harness.rag.embeddings import Embedder
from app.harness.rag.knowledge_base import KnowledgeBase
from app.models.kb import EMBEDDING_DIM, KbChunk

log = get_logger(__name__)
SKIP_SECTIONS = frozenset({"Related", "Related articles"})


@dataclass(frozen=True)
class ChunkRow:
    chunk_id: str
    policy_id: str
    title: str
    category: str
    section: str
    text: str
    agent_reference_only: bool

    @property
    def embedding_text(self) -> str:
        return f"{self.title} | {self.section}\n{self.text}"

    def content_hash(self, model: str) -> str:
        return hashlib.sha256(f"{model}\n{self.embedding_text}\n{self.agent_reference_only}".encode()).hexdigest()


@dataclass
class IngestReport:
    total: int
    embedded: int
    unchanged: int
    deleted: int
    model: str


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "section"


def build_chunks(kb: KnowledgeBase) -> list[ChunkRow]:
    rows: list[ChunkRow] = []
    seen: dict[str, int] = {}
    for ch in kb.chunks:
        if ch.section in SKIP_SECTIONS:
            continue
        a = ch.article
        base = f"{a.policy_id}:{_slug(ch.section)}"
        seen[base] = seen.get(base, 0) + 1
        cid = base if seen[base] == 1 else f"{base}-{seen[base]}"
        rows.append(ChunkRow(cid, a.policy_id, a.title, a.category, ch.section, ch.text, a.agent_reference_only))
    return rows


async def ingest(engine: AsyncEngine, kb: KnowledgeBase, embedder: Embedder, *, batch: int = 64) -> IngestReport:
    if embedder.dim != EMBEDDING_DIM:
        raise ValueError(f"embedding model {embedder.model_name} has {embedder.dim} dimensions; "
                         f"kb_chunks.embedding is vector({EMBEDDING_DIM}) - add a migration first")
    model = embedder.model_name
    rows = build_chunks(kb)
    wanted = {r.chunk_id: r for r in rows}
    async with engine.connect() as conn:
        existing = dict((await conn.execute(sa.select(KbChunk.chunk_id, KbChunk.content_hash))).all())
    todo = [r for r in rows if existing.get(r.chunk_id) != r.content_hash(model)]
    stale = [cid for cid in existing if cid not in wanted]

    vectors: list[list[float]] = []
    for i in range(0, len(todo), batch):  # embed before opening the write transaction
        vectors += embedder.embed_documents([r.embedding_text for r in todo[i:i + batch]])

    async with engine.begin() as conn:
        if stale:
            await conn.execute(sa.delete(KbChunk).where(KbChunk.chunk_id.in_(stale)))
        for r, vec in zip(todo, vectors, strict=True):
            values = {"chunk_id": r.chunk_id, "policy_id": r.policy_id, "title": r.title, "category": r.category,
                      "section": r.section, "text": r.text, "agent_reference_only": r.agent_reference_only,
                      "content_hash": r.content_hash(model), "embedding_model": model, "embedding": vec}
            stmt = insert(KbChunk).values(**values)
            await conn.execute(stmt.on_conflict_do_update(
                index_elements=[KbChunk.chunk_id],
                set_={k: stmt.excluded[k] for k in values if k != "chunk_id"} | {"ingested_at": sa.func.now()}))
    report = IngestReport(total=len(rows), embedded=len(todo), unchanged=len(rows) - len(todo), deleted=len(stale),
                          model=model)
    log.info("kb_ingested", **report.__dict__, fingerprint=kb.fingerprint)
    return report
