"""Cross-cutting platform tables: audit log and idempotency records."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, created_at, enum_type
from app.domain import enums as E


class AuditLog(Base):
    """Append-only record of every sensitive read and every transactional write."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        sa.Index("ix_audit_logs_resource", "resource_type", "resource_id"),
        sa.Index("ix_audit_logs_customer_time", "customer_id", "occurred_at"),
    )

    audit_id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    occurred_at: Mapped[datetime] = created_at()
    actor_type: Mapped[str] = mapped_column(sa.String(20), nullable=False)  # customer | agent | staff | system
    actor_id: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    customer_id: Mapped[int | None] = mapped_column(sa.BigInteger)  # data subject / on-behalf-of
    agent_run_id: Mapped[str | None] = mapped_column(sa.String(64))
    action: Mapped[str] = mapped_column(sa.String(80), nullable=False)  # e.g. refund.create
    resource_type: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(sa.String(80))
    outcome: Mapped[E.AuditOutcome] = mapped_column(enum_type(E.AuditOutcome), nullable=False)
    request_id: Mapped[str | None] = mapped_column(sa.String(128))
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")  # redacted


class IdempotencyRecord(Base):
    """Stored outcome of a write keyed by (principal scope, Idempotency-Key).

    Written in the *same transaction* as the business write, so a replay can never observe a
    committed write without its stored response (or vice versa).
    """

    __tablename__ = "idempotency_records"
    __table_args__ = (sa.UniqueConstraint("scope", "idempotency_key", name="uq_idempotency_scope_key"),)

    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    scope: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(sa.String(128), nullable=False)
    operation: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    request_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    response_body: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = created_at()
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False, index=True)
