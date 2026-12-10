"""Persistence for the agent orchestration tier (sessions, messages, runs, steps, tools, actions)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on

from app.domain import enums as E
from app.models import (
    AgentMessage,
    AgentPendingAction,
    AgentRun,
    AgentRunStep,
    AgentSession,
    AgentToolInvocation,
)
from app.repositories.base import Repository, paginate


class AgentRepository(Repository):
    # ---- sessions -----------------------------------------------------------------------
    async def get_session(self, session_id: str) -> AgentSession | None:
        return await self.session.get(AgentSession, session_id, populate_existing=True)

    async def create_session(self, session_id: str, customer_id: int) -> AgentSession:
        # App clock, like release_run_slot: mixing in the DB's now() let a newer session sort as older.
        obj = AgentSession(session_id=session_id, customer_id=customer_id, last_activity_at=datetime.now(UTC))
        self.session.add(obj)
        await self.session.flush()
        return obj

    async def list_sessions(self, customer_id: int, status: E.SessionStatus, page: int,
                            page_size: int) -> tuple[Sequence[sa.Row], int]:
        """A customer's sessions, most recently active first (the sidebar order)."""
        stmt = (sa.select(AgentSession)
                .where(AgentSession.customer_id == customer_id, AgentSession.status == status)
                .order_by(AgentSession.last_activity_at.desc(), AgentSession.session_id))
        return await paginate(self.session, stmt, page, page_size)

    async def first_user_messages(self, session_ids: Sequence[str]) -> dict[str, str]:
        """The opening question of each session (titles are derived from it, not stored)."""
        if not session_ids:
            return {}
        stmt = (sa.select(AgentMessage.session_id, AgentMessage.content)
                .where(AgentMessage.session_id.in_(session_ids), AgentMessage.role == E.ChatRole.USER)
                .order_by(AgentMessage.session_id, AgentMessage.created_at, AgentMessage.message_id)
                .ext(distinct_on(AgentMessage.session_id)))
        return {sid: content for sid, content in (await self.session.execute(stmt)).all()}

    async def close_session(self, session_id: str, now: datetime) -> None:
        await self.session.execute(
            sa.update(AgentSession).where(AgentSession.session_id == session_id)
            .values(status=E.SessionStatus.CLOSED, last_activity_at=now))

    async def acquire_run_slot(self, session_id: str, run_id: uuid.UUID, now: datetime, stale_after_s: int) -> bool:
        """Atomically claim the session for one run (single-flight across replicas)."""
        stale = now - timedelta(seconds=stale_after_s)
        result = await self.session.execute(
            sa.update(AgentSession)
            .where(AgentSession.session_id == session_id,
                   sa.or_(AgentSession.active_run_id.is_(None), AgentSession.active_run_started_at < stale))
            .values(active_run_id=run_id, active_run_started_at=now, last_activity_at=now,
                    run_count=AgentSession.run_count + 1))
        return (result.rowcount or 0) == 1

    async def release_run_slot(self, session_id: str, run_id: uuid.UUID, *, intent: str | None,
                               messages_added: int, now: datetime) -> None:
        values: dict = {"active_run_id": None, "active_run_started_at": None, "last_activity_at": now,
                        "message_count": AgentSession.message_count + messages_added}
        if intent:
            values["last_intent"] = intent
        await self.session.execute(
            sa.update(AgentSession)
            .where(AgentSession.session_id == session_id, AgentSession.active_run_id == run_id)
            .values(**values))

    # ---- messages -----------------------------------------------------------------------
    async def add_message(self, session_id: str, run_id: uuid.UUID | None, role: E.ChatRole, content: str,
                          metadata: dict | None = None) -> AgentMessage:
        msg = AgentMessage(session_id=session_id, run_id=run_id, role=role, content=content,
                           metadata_=metadata or {})
        self.session.add(msg)
        await self.session.flush()
        return msg

    async def recent_messages(self, session_id: str, limit: int) -> list[AgentMessage]:
        stmt = (sa.select(AgentMessage).where(AgentMessage.session_id == session_id)
                .order_by(AgentMessage.created_at.desc()).limit(limit))
        return list(reversed((await self.session.scalars(stmt)).all()))

    async def messages_after(self, session_id: str, through_id: uuid.UUID | None, limit: int) -> list[AgentMessage]:
        """The latest ``limit`` messages not yet covered by the session's history summary, oldest first."""
        stmt = self._after_cursor(sa.select(AgentMessage).where(AgentMessage.session_id == session_id), through_id)
        stmt = stmt.order_by(AgentMessage.created_at.desc(), AgentMessage.message_id.desc()).limit(limit)
        return list(reversed((await self.session.scalars(stmt)).all()))

    def _after_cursor(self, stmt: sa.Select, through_id: uuid.UUID | None) -> sa.Select:
        if through_id is None:
            return stmt
        cutoff = sa.select(AgentMessage.created_at).where(AgentMessage.message_id == through_id).scalar_subquery()
        return stmt.where(AgentMessage.created_at > cutoff)

    async def unsummarized_turns(self, session_id: str, through_id: uuid.UUID | None,
                                 keep: int) -> tuple[int, datetime | None]:
        """Customer messages (turns) after the summary cursor, and when the last ``keep`` of them began.

        The second value bounds what a roll may fold: everything before it is foldable, the rest stays verbatim.
        It is None when there are no more than ``keep`` unsummarized turns.
        """
        users = self._after_cursor(sa.select(AgentMessage.created_at).where(
            AgentMessage.session_id == session_id, AgentMessage.role == E.ChatRole.USER), through_id)
        count = await self.session.scalar(sa.select(sa.func.count()).select_from(users.subquery()))
        tail_start = await self.session.scalar(
            users.order_by(AgentMessage.created_at.desc(), AgentMessage.message_id.desc()).offset(keep - 1).limit(1))
        return int(count or 0), (tail_start if (count or 0) > keep else None)

    async def oldest_messages_after(self, session_id: str, through_id: uuid.UUID | None, before: datetime,
                                    limit: int) -> list[AgentMessage]:
        """The first ``limit`` messages after the summary cursor and before ``before``, oldest first."""
        stmt = self._after_cursor(sa.select(AgentMessage).where(
            AgentMessage.session_id == session_id, AgentMessage.created_at < before), through_id)
        stmt = stmt.order_by(AgentMessage.created_at, AgentMessage.message_id).limit(limit)
        return list((await self.session.scalars(stmt)).all())

    async def save_history_summary(self, session_id: str, *, expected_through: uuid.UUID | None, summary: str,
                                   through_id: uuid.UUID, turns: int) -> bool:
        """Optimistic write: only applies if no other writer moved the summary since it was read."""
        result = await self.session.execute(
            sa.update(AgentSession)
            .where(AgentSession.session_id == session_id,
                   AgentSession.summary_through_message_id.is_not_distinct_from(expected_through))
            .values(history_summary=summary, summary_through_message_id=through_id, summary_turns=turns))
        return result.rowcount == 1

    async def list_messages(self, session_id: str, page: int, page_size: int) -> tuple[Sequence[sa.Row], int]:
        stmt = (sa.select(AgentMessage).where(AgentMessage.session_id == session_id)
                .order_by(AgentMessage.created_at, AgentMessage.message_id))
        return await paginate(self.session, stmt, page, page_size)

    async def get_message(self, message_id: uuid.UUID | None) -> AgentMessage | None:
        return None if message_id is None else await self.session.get(AgentMessage, message_id)

    # ---- runs ----------------------------------------------------------------------------
    async def create_run(self, run: AgentRun) -> AgentRun:
        self.session.add(run)
        await self.session.flush()
        return run

    async def get_run(self, run_id: uuid.UUID) -> AgentRun | None:
        return await self.session.get(AgentRun, run_id, populate_existing=True)

    async def runs_for_session(self, session_id: str, limit: int = 50) -> Sequence[AgentRun]:
        stmt = (sa.select(AgentRun).where(AgentRun.session_id == session_id)
                .order_by(AgentRun.started_at).limit(limit))
        return (await self.session.scalars(stmt)).all()

    async def add_run_usage(self, run_id: uuid.UUID, *, input_tokens: int, output_tokens: int,
                            cost_usd: float) -> None:
        """Post-run model calls (history summary): add their usage to the run that triggered them."""
        await self.session.execute(sa.update(AgentRun).where(AgentRun.run_id == run_id).values(
            llm_calls=AgentRun.llm_calls + 1, input_tokens=AgentRun.input_tokens + input_tokens,
            output_tokens=AgentRun.output_tokens + output_tokens,
            cost_usd=sa.func.coalesce(AgentRun.cost_usd, 0) + cost_usd))

    async def update_run(self, run_id: uuid.UUID, **values) -> None:
        await self.session.execute(sa.update(AgentRun).where(AgentRun.run_id == run_id).values(**values))

    # ---- steps & tools -------------------------------------------------------------------
    def add_step(self, step: AgentRunStep) -> None:
        self.session.add(step)

    def add_tool_invocation(self, inv: AgentToolInvocation) -> None:
        self.session.add(inv)

    async def steps(self, run_ids: Sequence[uuid.UUID]) -> Sequence[AgentRunStep]:
        if not run_ids:
            return []
        stmt = (sa.select(AgentRunStep).where(AgentRunStep.run_id.in_(run_ids))
                .order_by(AgentRunStep.run_id, AgentRunStep.seq))
        return (await self.session.scalars(stmt)).all()

    async def tools(self, run_ids: Sequence[uuid.UUID]) -> Sequence[AgentToolInvocation]:
        if not run_ids:
            return []
        stmt = (sa.select(AgentToolInvocation).where(AgentToolInvocation.run_id.in_(run_ids))
                .order_by(AgentToolInvocation.created_at))
        return (await self.session.scalars(stmt)).all()

    # ---- pending actions ------------------------------------------------------------------
    def add_action(self, action: AgentPendingAction) -> None:
        self.session.add(action)

    async def get_action(self, action_id: uuid.UUID, *, for_update: bool = False) -> AgentPendingAction | None:
        stmt = sa.select(AgentPendingAction).where(AgentPendingAction.action_id == action_id)
        if for_update:
            stmt = stmt.with_for_update()
        return await self.session.scalar(stmt.execution_options(populate_existing=True))

    async def pending_actions(self, session_id: str, now: datetime) -> Sequence[AgentPendingAction]:
        stmt = (sa.select(AgentPendingAction)
                .where(AgentPendingAction.session_id == session_id,
                       AgentPendingAction.status == E.PendingActionStatus.PENDING,
                       AgentPendingAction.expires_at > now)
                .order_by(AgentPendingAction.created_at.desc()))
        return (await self.session.scalars(stmt)).all()

    async def list_actions(self, session_id: str) -> Sequence[AgentPendingAction]:
        stmt = (sa.select(AgentPendingAction).where(AgentPendingAction.session_id == session_id)
                .order_by(AgentPendingAction.created_at.desc()).limit(100))
        return (await self.session.scalars(stmt)).all()

    async def supersede_pending(self, session_id: str, now: datetime, except_id: uuid.UUID | None = None) -> None:
        stmt = (sa.update(AgentPendingAction)
                .where(AgentPendingAction.session_id == session_id,
                       AgentPendingAction.status == E.PendingActionStatus.PENDING)
                .values(status=E.PendingActionStatus.SUPERSEDED, decided_at=now))
        if except_id is not None:
            stmt = stmt.where(AgentPendingAction.action_id != except_id)
        await self.session.execute(stmt)
