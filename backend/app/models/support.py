"""Support tickets, ticket messages, the legacy agent audit log and the human approval queue."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, created_at, enum_type, flag, money, pk, updated_at
from app.domain import enums as E


class SupportTicket(Base):
    __tablename__ = "support_tickets"
    __table_args__ = (sa.CheckConstraint("contact_count >= 1", name="contact_count_pos"),)

    ticket_id: Mapped[int] = pk()
    ticket_number: Mapped[str] = mapped_column(sa.String(32), nullable=False, unique=True)
    customer_id: Mapped[int | None] = mapped_column(sa.ForeignKey("customers.customer_id"), index=True)
    order_id: Mapped[int | None] = mapped_column(sa.ForeignKey("orders.order_id"), index=True)
    channel: Mapped[E.TicketChannel] = mapped_column(
        enum_type(E.TicketChannel), nullable=False, server_default=E.TicketChannel.CHAT.value)
    category: Mapped[E.TicketCategory | None] = mapped_column(enum_type(E.TicketCategory))
    subject: Mapped[str | None] = mapped_column(sa.String(255))
    status: Mapped[E.TicketStatus] = mapped_column(
        enum_type(E.TicketStatus), nullable=False, server_default=E.TicketStatus.OPEN.value)
    priority: Mapped[E.TicketPriority] = mapped_column(
        enum_type(E.TicketPriority), nullable=False, server_default=E.TicketPriority.NORMAL.value)
    escalated: Mapped[bool] = flag()
    escalation_reason: Mapped[str | None] = mapped_column(sa.Text)
    assigned_to: Mapped[E.AssignedTo] = mapped_column(
        enum_type(E.AssignedTo), nullable=False, server_default=E.AssignedTo.BOT.value)
    assigned_staff_id: Mapped[int | None] = mapped_column(sa.ForeignKey("support_staff.staff_id"))
    sentiment: Mapped[E.Sentiment | None] = mapped_column(enum_type(E.Sentiment))
    policy_id_cited: Mapped[str | None] = mapped_column(sa.String(20))
    contact_count: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="1")
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()

    messages: Mapped[list[TicketMessage]] = relationship(lazy="raise", order_by="TicketMessage.message_id")


class TicketMessage(Base):
    __tablename__ = "ticket_messages"

    message_id: Mapped[int] = pk()
    ticket_id: Mapped[int] = mapped_column(
        sa.ForeignKey("support_tickets.ticket_id", ondelete="CASCADE"), nullable=False, index=True)
    sender: Mapped[E.MessageSender] = mapped_column(enum_type(E.MessageSender), nullable=False)
    body: Mapped[str] = mapped_column(sa.Text, nullable=False)
    created_at: Mapped[datetime] = created_at()


class AgentAction(Base):
    """Legacy per-ticket agent audit log imported from `_DB`. New runs are traced in agent_run_steps."""

    __tablename__ = "agent_actions"
    __table_args__ = (sa.Index("ix_agent_actions_ticket_step", "ticket_id", "step_number"),)

    action_id: Mapped[int] = pk()
    ticket_id: Mapped[int] = mapped_column(
        sa.ForeignKey("support_tickets.ticket_id", ondelete="CASCADE"), nullable=False)
    step_number: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    action_type: Mapped[E.AgentActionType] = mapped_column(enum_type(E.AgentActionType), nullable=False)
    tool_name: Mapped[str | None] = mapped_column(sa.String(80))
    input_json: Mapped[str | None] = mapped_column(sa.Text)
    output_json: Mapped[str | None] = mapped_column(sa.Text)
    policy_id: Mapped[str | None] = mapped_column(sa.String(20))
    risk_level: Mapped[E.RiskLevel] = mapped_column(
        enum_type(E.RiskLevel), nullable=False, server_default=E.RiskLevel.LOW.value)
    requires_approval: Mapped[bool] = flag()
    status: Mapped[E.AgentActionStatus] = mapped_column(
        enum_type(E.AgentActionStatus), nullable=False, server_default=E.AgentActionStatus.COMPLETED.value)
    input_tokens: Mapped[int | None] = mapped_column(sa.Integer)
    output_tokens: Mapped[int | None] = mapped_column(sa.Integer)
    latency_ms: Mapped[int | None] = mapped_column(sa.Integer)
    created_at: Mapped[datetime] = created_at()


class Approval(Base):
    """Human sign-off queue for actions beyond agent authority (order value > $100, REF-002).

    ``approval_type`` / ``order_id`` / ``payload`` are additions over `_DB/schema.sql` so an approval
    can be executed mechanically when a staff member approves it (NULL on imported legacy rows).
    """

    __tablename__ = "approvals"

    approval_id: Mapped[int] = pk()
    action_id: Mapped[int | None] = mapped_column(sa.ForeignKey("agent_actions.action_id"))
    ticket_id: Mapped[int] = mapped_column(sa.ForeignKey("support_tickets.ticket_id"), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(sa.Text, nullable=False)
    amount_cents: Mapped[int | None] = money(nullable=True, default=None)
    status: Mapped[E.ApprovalStatus] = mapped_column(
        enum_type(E.ApprovalStatus), nullable=False, server_default=E.ApprovalStatus.PENDING.value, index=True)
    decided_by: Mapped[int | None] = mapped_column(sa.ForeignKey("support_staff.staff_id"))
    requested_at: Mapped[datetime] = created_at()
    decided_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(sa.Text)
    approval_type: Mapped[E.ApprovalType | None] = mapped_column(enum_type(E.ApprovalType))
    order_id: Mapped[int | None] = mapped_column(sa.ForeignKey("orders.order_id"), index=True)
    payload: Mapped[dict | None] = mapped_column(JSONB)

    ticket: Mapped[SupportTicket] = relationship(lazy="raise")

