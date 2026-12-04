"""Policy knowledge-base chunks with embeddings, for hybrid retrieval (docs/AGENT_DESIGN.md §7).

Written only by the ingestion job (``python -m scripts.ingest_kb``); read by the ``/kb/search``
Tool API. The Markdown files in ``_KB/`` stay the source of truth.
"""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, created_at

EMBEDDING_DIM = 768  # nomic-embed-text via Ollama; a model with another size needs a migration


class KbChunk(Base):
    __tablename__ = "kb_chunks"
    __table_args__ = (sa.Index("ix_kb_chunks_policy_id", "policy_id"),)

    chunk_id: Mapped[str] = mapped_column(sa.String(120), primary_key=True)  # "<policy_id>:<section-slug>"
    policy_id: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    title: Mapped[str] = mapped_column(sa.String(300), nullable=False)
    category: Mapped[str] = mapped_column(sa.String(60), nullable=False)
    section: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    text: Mapped[str] = mapped_column(sa.Text, nullable=False)
    agent_reference_only: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.false())
    content_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    embedding_model: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM), nullable=False)
    ingested_at: Mapped[datetime] = created_at()
