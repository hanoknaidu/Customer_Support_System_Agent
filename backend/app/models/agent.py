"""Agent orchestration persistence: sessions, messages, runs, steps, tool invocations, pending actions.

This is the agent tier's *own* state. It never holds commerce data beyond redacted summaries; the
agent reaches orders/refunds/etc. only through the Tool APIs.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, created_at, enum_type, updated_at
from app.domain import enums as E


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)


class AgentSession(Base):
    __tablename__ = "agent_sessions"

    session_id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.customer_id"), nullable=False, index=True)
    status: Mapped[E.SessionStatus] = mapped_column(
        enum_type(E.SessionStatus), nullable=False, server_default=E.SessionStatus.ACTIVE.value)
    channel: Mapped[str] = mapped_column(sa.String(20), nullable=False, server_default="chat")
    message_count: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    run_count: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    # Single-flight guard: one active run per session across all replicas.
    active_run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid)
    active_run_started_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    last_intent: Mapped[str | None] = mapped_column(sa.String(40))
    # Rolling chat-history summary (docs/AGENT_HARNESS_PLAN.md §4.1): covers every message up to and
    # including summary_through_message_id, i.e. summary_turns completed turns.
    history_summary: Mapped[str | None] = mapped_column(sa.Text)
    summary_through_message_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid)
    summary_turns: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    last_activity_at: Mapped[datetime] = created_at()
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()


class AgentMessage(Base):
    __tablename__ = "agent_messages"
    __table_args__ = (sa.Index("ix_agent_messages_session_created", "session_id", "created_at"),)

    message_id: Mapped[uuid.UUID] = _uuid_pk()
    session_id: Mapped[str] = mapped_column(
        sa.ForeignKey("agent_sessions.session_id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid)
    role: Mapped[E.ChatRole] = mapped_column(enum_type(E.ChatRole), nullable=False)
    content: Mapped[str] = mapped_column(sa.Text, nullable=False)  # already scrubbed of card data
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, server_default="{}")
    created_at: Mapped[datetime] = created_at()


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (sa.Index("ix_agent_runs_session_started", "session_id", "started_at"),)

    run_id: Mapped[uuid.UUID] = _uuid_pk()
    session_id: Mapped[str] = mapped_column(
        sa.ForeignKey("agent_sessions.session_id", ondelete="CASCADE"), nullable=False)
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.customer_id"), nullable=False, index=True)
    trigger: Mapped[E.RunTrigger] = mapped_column(enum_type(E.RunTrigger), nullable=False)
    status: Mapped[E.RunStatus] = mapped_column(
        enum_type(E.RunStatus), nullable=False, server_default=E.RunStatus.RUNNING.value, index=True)
    intent: Mapped[str | None] = mapped_column(sa.String(40))
    intent_confidence: Mapped[float | None] = mapped_column(sa.Float)
    user_message_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid)
    assistant_message_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid)
    model: Mapped[str | None] = mapped_column(sa.String(64))
    provider: Mapped[str | None] = mapped_column(sa.String(20))
    iterations: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    stop_reason: Mapped[str | None] = mapped_column(sa.String(32))
    cost_usd: Mapped[float | None] = mapped_column(sa.Numeric(12, 6, asdecimal=False))
    llm_calls: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    tool_calls: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    input_tokens: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    output_tokens: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    cache_read_tokens: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    cache_write_tokens: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="0")
    policy_ids: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    error_code: Mapped[str | None] = mapped_column(sa.String(64))
    error_message: Mapped[str | None] = mapped_column(sa.String(500))
    correlation_id: Mapped[str | None] = mapped_column(sa.String(128))
    started_at: Mapped[datetime] = created_at()
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(sa.Integer)


class AgentRunStep(Base):
    __tablename__ = "agent_run_steps"
    __table_args__ = (sa.UniqueConstraint("run_id", "seq", name="uq_agent_run_steps_run_seq"),)

    step_id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("agent_runs.run_id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    step_type: Mapped[E.StepType] = mapped_column(enum_type(E.StepType), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    status: Mapped[E.StepStatus] = mapped_column(enum_type(E.StepStatus), nullable=False)
    summary: Mapped[str | None] = mapped_column(sa.String(1000))
    data: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")  # redacted
    duration_ms: Mapped[int | None] = mapped_column(sa.Integer)
    created_at: Mapped[datetime] = created_at()


class AgentToolInvocation(Base):
    __tablename__ = "agent_tool_invocations"
    __table_args__ = (sa.Index("ix_agent_tool_invocations_run", "run_id", "created_at"),)

    invocation_id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("agent_runs.run_id", ondelete="CASCADE"), nullable=False)
    step_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid)
    tool_name: Mapped[str] = mapped_column(sa.String(80), nullable=False, index=True)
    tool_call_id: Mapped[str | None] = mapped_column(sa.String(80))
    http_method: Mapped[str | None] = mapped_column(sa.String(8))
    http_route: Mapped[str | None] = mapped_column(sa.String(200))  # templated, never raw ids
    request_args: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")  # redacted
    http_status: Mapped[int | None] = mapped_column(sa.Integer)
    outcome: Mapped[E.ToolOutcome] = mapped_column(enum_type(E.ToolOutcome), nullable=False)
    error_code: Mapped[str | None] = mapped_column(sa.String(64))
    attempts: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="1")
    latency_ms: Mapped[int | None] = mapped_column(sa.Integer)
    response_bytes: Mapped[int | None] = mapped_column(sa.Integer)
    response_summary: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")  # redacted
    created_at: Mapped[datetime] = created_at()


class AgentPendingAction(Base):
    """A transactional action the agent *proposed*. Executed only after explicit customer confirmation."""

    __tablename__ = "agent_pending_actions"
    __table_args__ = (sa.Index("ix_agent_pending_actions_session_status", "session_id", "status"),)

    action_id: Mapped[uuid.UUID] = _uuid_pk()
    session_id: Mapped[str] = mapped_column(
        sa.ForeignKey("agent_sessions.session_id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, nullable=False)
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.customer_id"), nullable=False)
    action_type: Mapped[E.ActionType] = mapped_column(enum_type(E.ActionType), nullable=False)
    order_number: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    arguments: Mapped[dict] = mapped_column(JSONB, nullable=False)
    summary: Mapped[str] = mapped_column(sa.String(1000), nullable=False)
    preview: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    policy_ids: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    status: Mapped[E.PendingActionStatus] = mapped_column(
        enum_type(E.PendingActionStatus), nullable=False, server_default=E.PendingActionStatus.PENDING.value)
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = created_at()
