"""agent gateway + RAG: pgvector extension, kb_chunks, run provider/iterations/stop_reason/cost

Revision ID: b7c2e41a9d03
Revises: 615f426841f4
Create Date: 2026-11-26 09:00:00
"""

from collections.abc import Sequence

import pgvector.sqlalchemy
import sqlalchemy as sa

from alembic import op

revision: str = "b7c2e41a9d03"
down_revision: str | None = "615f426841f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "kb_chunks",
        sa.Column("chunk_id", sa.String(length=120), nullable=False),
        sa.Column("policy_id", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("category", sa.String(length=60), nullable=False),
        sa.Column("section", sa.String(length=200), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("agent_reference_only", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("embedding_model", sa.String(length=120), nullable=False),
        sa.Column("embedding", pgvector.sqlalchemy.Vector(dim=384), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("chunk_id", name=op.f("pk_kb_chunks")),
    )
    op.create_index("ix_kb_chunks_policy_id", "kb_chunks", ["policy_id"], unique=False)
    # ~500 rows: exact (sequential) cosine search is fast enough, so no ANN index to tune.

    op.add_column("agent_runs", sa.Column("provider", sa.String(length=20), nullable=True))
    op.add_column("agent_runs", sa.Column("iterations", sa.Integer(), server_default="0", nullable=False))
    op.add_column("agent_runs", sa.Column("stop_reason", sa.String(length=32), nullable=True))
    op.add_column("agent_runs", sa.Column("cost_usd", sa.Numeric(precision=12, scale=6, asdecimal=False),
                                          nullable=True))


def downgrade() -> None:
    op.drop_column("agent_runs", "cost_usd")
    op.drop_column("agent_runs", "stop_reason")
    op.drop_column("agent_runs", "iterations")
    op.drop_column("agent_runs", "provider")
    op.drop_index("ix_kb_chunks_policy_id", table_name="kb_chunks")
    op.drop_table("kb_chunks")
    # The vector extension is left installed: other objects may depend on it.
