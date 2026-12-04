"""Ingest the policy knowledge base into the vector index (kb_chunks). Safe to rerun.

    python -m scripts.ingest_kb             # embed new/changed chunks, delete removed ones
    python -m scripts.ingest_kb --rebuild   # re-embed everything (e.g. after changing the model)

Uses KB_PATH, KB_EMBEDDING_MODEL and DATABASE_URL from the environment / .env.
"""

from __future__ import annotations

import argparse
import asyncio
import time

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.harness.rag.embeddings import build_embedder
from app.harness.rag.ingest import ingest
from app.harness.rag.knowledge_base import KnowledgeBase
from app.main import _placeholders
from app.models.kb import KbChunk


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rebuild", action="store_true", help="delete all chunks first and re-embed everything")
    args = ap.parse_args()
    s = get_settings()
    embedder = build_embedder(s)
    if embedder is None:
        print("KB_EMBEDDING_PROVIDER=none: nothing to ingest (retrieval runs on BM25 only).")
        return 0
    kb = KnowledgeBase(s.kb_path, _placeholders(s)).load()
    engine = create_async_engine(s.database_url)
    try:
        if args.rebuild:
            async with engine.begin() as conn:
                await conn.execute(sa.delete(KbChunk))
        t0 = time.perf_counter()
        r = await ingest(engine, kb, embedder)
        print(f"kb_chunks: {r.total} chunks from {len(kb.articles)} articles | embedded {r.embedded}, "
              f"unchanged {r.unchanged}, deleted {r.deleted} | {r.model} | {time.perf_counter() - t0:.1f}s")
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
