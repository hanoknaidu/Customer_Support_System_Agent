"""Conversation management for the frontend: list, create, close, and pre-flight checks for a chat turn.

A conversation is an ``agent_sessions`` row. This module only manages the conversation records; replies
still come from :class:`app.harness.service.AgentService`, which it never reaches into.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.core.security import Principal, Role
from app.domain import enums as E
from app.models import AgentSession
from app.repositories.agent import AgentRepository
from app.schemas.agent import ConversationOut
from app.schemas.common import Page, parse_customer_ref
from app.services.platform import utcnow

TITLE_MAX_LENGTH = 48
FALLBACK_TITLE = "New conversation"
_GREETING = re.compile(r"^(hi|hello|hey|good (morning|afternoon|evening))( there)?[\s,.!:;-]+", re.IGNORECASE)
_TRAILING = re.compile(r"[\s.,!?;:]+$")


def derive_title(first_question: str | None, max_length: int = TITLE_MAX_LENGTH) -> str:
    """Same rules as the frontend's ``generateTitle`` (frontend/src/lib/title.ts), so a title never changes
    between the optimistic UI and the server's list."""
    text = re.sub(r"\s+", " ", first_question or "").strip()
    text = _TRAILING.sub("", _GREETING.sub("", text))
    if not text:
        return FALLBACK_TITLE
    text = text[0].upper() + text[1:]
    if len(text) <= max_length:
        return text
    cut = text[:max_length]
    last_space = cut.rfind(" ")
    head = cut[:last_space] if last_space > max_length * 0.6 else cut
    return re.sub(r"[\s.,!?;:-]+$", "", head) + "…"


def require_customer(principal: Principal, ref: str = "me") -> int:
    """Conversations belong to customers; staff read them through the observability endpoints."""
    if principal.role is not Role.CUSTOMER or principal.customer_id is None:
        raise ForbiddenError("Only customers have conversations.", code="CUSTOMER_TOKEN_REQUIRED")
    cid = principal.customer_id if ref == "me" else parse_customer_ref(ref)
    if cid != principal.customer_id:
        raise ForbiddenError("customer_id does not match the authenticated customer.", code="CUSTOMER_MISMATCH")
    return cid


class ConversationService:
    def __init__(self, session: AsyncSession, principal: Principal, settings: Settings) -> None:
        self.session = session
        self.repo = AgentRepository(session)
        self.p = principal
        self.s = settings

    def _busy(self, s: AgentSession, now: datetime) -> bool:
        stale = now - timedelta(seconds=self.s.agent_run_stale_after_s)
        return s.active_run_id is not None and (s.active_run_started_at is None or s.active_run_started_at >= stale)

    def _out(self, s: AgentSession, first_question: str | None, now: datetime) -> ConversationOut:
        return ConversationOut(session_id=s.session_id, title=derive_title(first_question), status=s.status.value,
                               message_count=s.message_count, busy=self._busy(s, now), created_at=s.created_at,
                               last_activity_at=s.last_activity_at)

    async def _owned_open(self, session_id: str, customer_id: int) -> AgentSession:
        s = await self.repo.get_session(session_id)
        if s is None or s.customer_id != customer_id or s.status is E.SessionStatus.CLOSED:
            raise NotFoundError("Conversation not found.", code="SESSION_NOT_FOUND")
        return s

    async def list(self, page: int, page_size: int) -> Page[ConversationOut]:
        cid = require_customer(self.p)
        rows, total = await self.repo.list_sessions(cid, E.SessionStatus.ACTIVE, page, page_size)
        sessions = [s for (s,) in rows]
        firsts = await self.repo.first_user_messages([s.session_id for s in sessions])
        now = utcnow()
        return Page(items=[self._out(s, firsts.get(s.session_id), now) for s in sessions], page=page,
                    page_size=page_size, total=total, has_next=page * page_size < total)

    async def create(self, session_id: str | None) -> tuple[ConversationOut, bool]:
        """Returns (conversation, created). Idempotent for an open conversation the caller owns."""
        cid = require_customer(self.p)
        if session_id:
            existing = await self.repo.get_session(session_id)
            if existing is not None:
                if existing.customer_id != cid or existing.status is E.SessionStatus.CLOSED:
                    raise ConflictError("That conversation id cannot be used.", code="SESSION_ID_UNAVAILABLE")
                first = (await self.repo.first_user_messages([session_id])).get(session_id)
                return self._out(existing, first, utcnow()), False
        s = await self.repo.create_session(session_id or f"S{uuid.uuid4().hex[:20]}", cid)
        await self.session.refresh(s)
        return self._out(s, None, utcnow()), True

    async def close(self, session_id: str) -> None:
        """Delete from the customer's point of view. The rows stay (status=closed) for audit and traces."""
        s = await self._owned_open(session_id, require_customer(self.p))
        now = utcnow()
        if self._busy(s, now):
            raise ConflictError("Wait for the current reply to finish, or stop it, before deleting.",
                                code="SESSION_BUSY")
        await self.repo.close_session(session_id, now)
        # A proposed refund/return/cancellation must not stay confirmable from a deleted conversation.
        await self.repo.supersede_pending(session_id, now)

    async def preflight_turn(self, customer_ref: str, session_id: str | None) -> None:
        """Checks done before a streamed turn opens its stream, so they fail as normal JSON errors."""
        cid = require_customer(self.p, customer_ref)
        if session_id is None:
            return
        s = await self.repo.get_session(session_id)
        if s is None:
            return  # the agent creates it on first use
        if s.customer_id != cid or s.status is E.SessionStatus.CLOSED:
            raise NotFoundError("Conversation not found.", code="SESSION_NOT_FOUND")
        if self._busy(s, utcnow()):
            raise ConflictError("The assistant is still answering your previous message.", code="SESSION_BUSY")
