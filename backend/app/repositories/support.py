"""Support tickets, approvals, audit log and idempotency records."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import selectinload

from app.domain import enums as E
from app.models import Approval, AuditLog, IdempotencyRecord, Order, SupportTicket, TicketMessage
from app.models.sequences import TICKET_NUMBER_SEQ
from app.repositories.base import Repository, apply_sort, paginate


class TicketRepository(Repository):
    _SORTABLE = {"created_at": SupportTicket.created_at, "updated_at": SupportTicket.updated_at,
                 "priority": SupportTicket.priority}

    async def next_ticket_number(self) -> str:
        return f"TKT-{int(await self.session.scalar(sa.select(TICKET_NUMBER_SEQ.next_value())))}"

    async def get_by_number(self, ticket_number: str) -> SupportTicket | None:
        stmt = (sa.select(SupportTicket).where(SupportTicket.ticket_number == ticket_number)
                .options(selectinload(SupportTicket.messages)))
        return await self.session.scalar(stmt)

    async def list_for_customer(self, customer_id: int, *, status: E.TicketStatus | None, sort: str | None,
                                page: int, page_size: int) -> tuple[Sequence[sa.Row], int]:
        stmt = (sa.select(SupportTicket, Order.order_number)
                .outerjoin(Order, Order.order_id == SupportTicket.order_id)
                .where(SupportTicket.customer_id == customer_id))
        if status:
            stmt = stmt.where(SupportTicket.status == status)
        stmt = apply_sort(stmt, sort, self._SORTABLE, "-created_at")
        return await paginate(self.session, stmt, page, page_size)

    async def open_ticket_for_order(self, customer_id: int, order_id: int,
                                    category: E.TicketCategory) -> SupportTicket | None:
        """Most recent unresolved ticket on the same order + category (repeat-contact rule, ESC-005)."""
        closed = [E.TicketStatus.RESOLVED, E.TicketStatus.CLOSED]
        stmt = (sa.select(SupportTicket)
                .where(SupportTicket.customer_id == customer_id, SupportTicket.order_id == order_id,
                       SupportTicket.category == category, SupportTicket.status.not_in(closed))
                .order_by(SupportTicket.created_at.desc()).limit(1).with_for_update())
        return await self.session.scalar(stmt)

    def add(self, obj: object) -> None:
        self.session.add(obj)

    def add_message(self, ticket_id: int, sender: E.MessageSender, body: str) -> None:
        self.session.add(TicketMessage(ticket_id=ticket_id, sender=sender, body=body))


class ApprovalRepository(Repository):
    async def get(self, approval_id: int, *, for_update: bool = False) -> Approval | None:
        stmt = (sa.select(Approval).where(Approval.approval_id == approval_id)
                .options(selectinload(Approval.ticket)))
        if for_update:
            stmt = stmt.with_for_update(of=Approval)
        return await self.session.scalar(stmt)

    async def list(self, *, status: E.ApprovalStatus | None, page: int, page_size: int) -> tuple[Sequence[sa.Row], int]:
        stmt = (sa.select(Approval, SupportTicket.ticket_number, Order.order_number)
                .join(SupportTicket, SupportTicket.ticket_id == Approval.ticket_id)
                .outerjoin(Order, Order.order_id == sa.func.coalesce(Approval.order_id, SupportTicket.order_id))
                .order_by(Approval.requested_at))
        if status:
            stmt = stmt.where(Approval.status == status)
        return await paginate(self.session, stmt, page, page_size)

    def add(self, obj: Approval) -> None:
        self.session.add(obj)


class AuditRepository(Repository):
    def add(self, entry: AuditLog) -> None:
        self.session.add(entry)


class IdempotencyRepository(Repository):
    async def get(self, scope: str, key: str, now: datetime) -> IdempotencyRecord | None:
        stmt = sa.select(IdempotencyRecord).where(
            IdempotencyRecord.scope == scope, IdempotencyRecord.idempotency_key == key,
            IdempotencyRecord.expires_at > now)
        return await self.session.scalar(stmt)

    async def claim(self, *, scope: str, key: str, operation: str, request_hash: str, expires_at: datetime) -> bool:
        """Insert a placeholder row. Returns False if (scope, key) already exists.

        Concurrent duplicates block on the unique index until the first transaction commits or
        rolls back, so at most one request ever performs the business write.
        """
        stmt = (pg_insert(IdempotencyRecord)
                .values(scope=scope, idempotency_key=key, operation=operation, request_hash=request_hash,
                        response_status=0, response_body={}, expires_at=expires_at)
                .on_conflict_do_nothing(constraint="uq_idempotency_scope_key")
                .returning(IdempotencyRecord.id))
        return (await self.session.scalar(stmt)) is not None

    async def complete(self, *, scope: str, key: str, status: int, body: dict) -> None:
        await self.session.execute(
            sa.update(IdempotencyRecord)
            .where(IdempotencyRecord.scope == scope, IdempotencyRecord.idempotency_key == key)
            .values(response_status=status, response_body=body))

    async def purge_expired(self, now: datetime) -> int:
        result = await self.session.execute(sa.delete(IdempotencyRecord).where(IdempotencyRecord.expires_at <= now))
        return result.rowcount or 0
