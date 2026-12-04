"""RAG: kb_chunks.embedding vector(384) -> vector(768) for local Ollama nomic-embed-text

Vectors of different sizes cannot be converted, so the chunks are deleted; re-ingest afterwards
with ``python -m scripts.ingest_kb`` (docker compose's migrate job runs it). Until then retrieval
reports ``bm25_not_ingested`` and runs on BM25 only. No ANN index exists (exact search on ~500 rows).

Revision ID: d9e3a7b61c05
Revises: c4d81f0e2a57
Create Date: 2026-12-04 00:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d9e3a7b61c05"
down_revision: str | None = "c4d81f0e2a57"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM kb_chunks")
    op.execute("ALTER TABLE kb_chunks ALTER COLUMN embedding TYPE vector(768)")


def downgrade() -> None:
    op.execute("DELETE FROM kb_chunks")
    op.execute("ALTER TABLE kb_chunks ALTER COLUMN embedding TYPE vector(384)")
