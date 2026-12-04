"""Read-side of the Agentic APIs: sessions, messages, runs, steps, tool invocations, traces.

Exposes structured execution events and audit metadata only — never chain-of-thought, prompts,
tokens or raw tool payloads (those were redacted/summarized before they were stored).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.core.security import Principal, Scope
from app.domain import enums as E
from app.models import AgentRun, AgentSession
from app.repositories.agent import AgentRepository
from app.schemas.agent import (
    Citation,
    MessageOut,
    PendingActionOut,
    RunOut,
    RunTraceOut,
    SessionOut,
    SessionTraceOut,
    StepOut,
    ToolInvocationOut,
    UsageOut,
)
from app.schemas.common import Page, customer_ref
from app.services.conversations import derive_title
from app.services.platform import utcnow


class AgentQueryService:
    def __init__(self, session: AsyncSession, principal: Principal) -> None:
        self.repo = AgentRepository(session)
        self.p = principal

    def _can_see(self, customer_id: int) -> bool:
        return self.p.has_scope(Scope.AGENT_ADMIN) or self.p.customer_id == customer_id

    async def _session(self, session_id: str) -> AgentSession:
        s = await self.repo.get_session(session_id)
        if s is None or not self._can_see(s.customer_id):
            raise NotFoundError("Session not found.", code="SESSION_NOT_FOUND")
        # A customer who deleted a conversation no longer sees it; staff still can, for audit.
        if s.status is E.SessionStatus.CLOSED and not self.p.has_scope(Scope.AGENT_ADMIN):
            raise NotFoundError("Session not found.", code="SESSION_NOT_FOUND")
        return s

    async def _run(self, run_id: uuid.UUID) -> AgentRun:
        r = await self.repo.get_run(run_id)
        if r is None or not self._can_see(r.customer_id):
            raise NotFoundError("Run not found.", code="RUN_NOT_FOUND")
        return r

    @staticmethod
    def run_out(r: AgentRun) -> RunOut:
        return RunOut(run_id=r.run_id, session_id=r.session_id, trigger=r.trigger.value, status=r.status.value,
                      intent=r.intent, intent_confidence=r.intent_confidence, model=r.model, provider=r.provider,
                      iterations=r.iterations, stop_reason=r.stop_reason, llm_calls=r.llm_calls,
                      tool_calls=r.tool_calls,
                      usage=UsageOut(llm_calls=r.llm_calls, input_tokens=r.input_tokens, output_tokens=r.output_tokens,
                                     cache_read_tokens=r.cache_read_tokens, cache_write_tokens=r.cache_write_tokens,
                                     cost_usd=r.cost_usd),
                      policy_ids=list(r.policy_ids or []), error_code=r.error_code, error_message=r.error_message,
                      correlation_id=r.correlation_id, started_at=r.started_at, finished_at=r.finished_at,
                      duration_ms=r.duration_ms)

    async def session(self, session_id: str) -> SessionOut:
        s = await self._session(session_id)
        pending = await self.repo.pending_actions(session_id, utcnow())
        first = (await self.repo.first_user_messages([session_id])).get(session_id)
        return SessionOut(session_id=s.session_id, title=derive_title(first), customer_id=customer_ref(s.customer_id), status=s.status.value,
                          channel=s.channel, message_count=s.message_count, run_count=s.run_count,
                          last_intent=s.last_intent, active_run_id=s.active_run_id, pending_actions=len(pending),
                          created_at=s.created_at, last_activity_at=s.last_activity_at)

    async def messages(self, session_id: str, page: int, page_size: int,
                       policy_titles: Mapping[str, str] | None = None) -> Page[MessageOut]:
        await self._session(session_id)
        rows, total = await self.repo.list_messages(session_id, page, page_size)
        titles = policy_titles or {}
        items = [MessageOut(message_id=m.message_id, run_id=m.run_id, role=m.role.value, content=m.content,
                            created_at=m.created_at, metadata=m.metadata_ or {},
                            citations=[Citation(policy_id=p, title=titles.get(p))
                                       for p in (m.metadata_ or {}).get("citations") or []][:12])
                 for (m,) in rows]
        return Page(items=items, page=page, page_size=page_size, total=total, has_next=page * page_size < total)

    async def actions(self, session_id: str) -> list[PendingActionOut]:
        await self._session(session_id)
        return [PendingActionOut(action_id=a.action_id, action_type=a.action_type.value, order_number=a.order_number,
                                 summary=a.summary, preview=a.preview, policy_ids=list(a.policy_ids or []),
                                 status=a.status.value, expires_at=a.expires_at, decided_at=a.decided_at,
                                 result=a.result, created_at=a.created_at)
                for a in await self.repo.list_actions(session_id)]

    async def run(self, run_id: uuid.UUID) -> RunOut:
        return self.run_out(await self._run(run_id))

    async def steps(self, run_id: uuid.UUID) -> list[StepOut]:
        await self._run(run_id)
        return [StepOut.model_validate(s, from_attributes=True) for s in await self.repo.steps([run_id])]

    async def tools(self, run_id: uuid.UUID) -> list[ToolInvocationOut]:
        await self._run(run_id)
        return [ToolInvocationOut.model_validate(t, from_attributes=True) for t in await self.repo.tools([run_id])]

    async def trace(self, run_id: uuid.UUID) -> RunTraceOut:
        return (await self._traces([await self._run(run_id)]))[0]

    async def session_traces(self, session_id: str) -> SessionTraceOut:
        await self._session(session_id)
        runs = list(await self.repo.runs_for_session(session_id))
        return SessionTraceOut(session_id=session_id, runs=await self._traces(runs))

    async def _traces(self, runs: list[AgentRun]) -> list[RunTraceOut]:
        ids = [r.run_id for r in runs]
        steps, tools = defaultdict(list), defaultdict(list)
        for s in await self.repo.steps(ids):
            steps[s.run_id].append(StepOut.model_validate(s, from_attributes=True))
        for t in await self.repo.tools(ids):
            tools[t.run_id].append(ToolInvocationOut.model_validate(t, from_attributes=True))
        out = []
        for r in runs:
            user = await self.repo.get_message(r.user_message_id)
            final = await self.repo.get_message(r.assistant_message_id)
            out.append(RunTraceOut(run=self.run_out(r), user_message=user.content if user else None,
                                   final_response=final.content if final else None,
                                   steps=steps[r.run_id], tools=tools[r.run_id]))
        return out

