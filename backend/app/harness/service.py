"""Agent orchestration service behind the Agentic APIs: chat turns and action confirmations.

This is the API layer -> harness boundary (docs/AGENT_HARNESS_PLAN.md §3): it builds one
:class:`AgentInput` per message, with the history read from the database. After every run it
writes the decision log entry and, off the reply path, rolls the chat-history summary forward.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.context import get_request_id
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, UpstreamUnavailableError
from app.core.logging import get_logger
from app.core.metrics import AGENT_RUN_LATENCY, AGENT_RUNS
from app.core.security import Principal, Role, TokenService
from app.domain import enums as E
from app.harness import guardrails
from app.harness.actions import ActionManager
from app.harness.context.history import ConversationHistory, group_turns, roll_plan
from app.harness.context.summarizer import HISTORY_SYSTEM, SummaryError, summarize, transcript
from app.harness.contract import AgentInput
from app.harness.decision_log import DecisionLog, RunEntry
from app.harness.gateway import LLMClient, ModelSpec
from app.harness.graph import RunDeps, StopReason, finalize, recursion_limit
from app.harness.prompts import build_system_prompt
from app.harness.recorder import RunRecorder
from app.harness.tools.client import ToolApiClient
from app.harness.tools.executor import ToolExecutor
from app.harness.tools.registry import tool_definitions
from app.models import AgentMessage, AgentPendingAction, AgentRun, AgentSession
from app.repositories.agent import AgentRepository
from app.schemas.agent import (
    ChatRequest,
    ChatResponse,
    Citation,
    ConfirmationRequest,
    EscalationOut,
    IntentOut,
    ToolUseSummary,
    UsageOut,
)
from app.schemas.common import customer_ref, parse_customer_ref

log = get_logger(__name__)

# Summarizer calls one background roll may make. A backlog larger than this is finished by later rolls.
_MAX_ROLL_BATCHES = 10


@dataclass
class _Run:
    run: AgentRun
    session: AgentSession
    recorder: RunRecorder
    started: float
    messages_added: int = 0
    model: ModelSpec | None = None
    iterations: int = 0
    stop_reason: str | None = None
    request: str = ""


class AgentService:
    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession], settings: Settings, llm: LLMClient,
                 tool_client: ToolApiClient, tokens: TokenService, graph) -> None:
        self.sf, self.s, self.llm, self.client, self.tokens, self.graph = (
            session_factory, settings, llm, tool_client, tokens, graph)
        self.system_prompt = build_system_prompt(settings)
        self.tools_schema = tool_definitions()
        self.decision_log = DecisionLog(settings.agent_decision_log_path)
        self._background: set[asyncio.Task] = set()

    # ------------------------------------------------------------------------------ background
    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def drain(self, wait_s: float | None = None) -> None:
        """Wait for post-run work (history summaries). Used at shutdown and by tests."""
        if self._background:
            await asyncio.wait(set(self._background), timeout=wait_s)

    # ------------------------------------------------------------------------------ helpers -
    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    def _resolve_customer(self, principal: Principal, ref: str) -> int:
        if principal.role is not Role.CUSTOMER or principal.customer_id is None:
            raise ForbiddenError("Only customers can chat with the assistant.", code="CUSTOMER_TOKEN_REQUIRED")
        cid = principal.customer_id if ref == "me" else parse_customer_ref(ref)
        if cid != principal.customer_id:
            raise ForbiddenError("customer_id does not match the authenticated customer.", code="CUSTOMER_MISMATCH")
        return cid

    async def _session(self, session_id: str | None, customer_id: int) -> AgentSession:
        async with self.sf() as s, s.begin():
            repo = AgentRepository(s)
            if session_id:
                existing = await repo.get_session(session_id)
                if existing is not None:
                    if existing.customer_id != customer_id:
                        raise NotFoundError("Session not found.", code="SESSION_NOT_FOUND")
                    return existing
            return await repo.create_session(session_id or f"S{uuid.uuid4().hex[:20]}", customer_id)

    async def _start_run(self, session: AgentSession, trigger: E.RunTrigger) -> _Run:
        run_id = uuid.uuid4()
        now = self._now()
        async with self.sf() as s, s.begin():
            repo = AgentRepository(s)
            if not await repo.acquire_run_slot(session.session_id, run_id, now, self.s.agent_run_stale_after_s):
                raise ConflictError("The assistant is still answering your previous message.", code="SESSION_BUSY")
            run = await repo.create_run(AgentRun(run_id=run_id, session_id=session.session_id,
                                                 customer_id=session.customer_id, trigger=trigger,
                                                 status=E.RunStatus.RUNNING, correlation_id=get_request_id(),
                                                 started_at=now))
        return _Run(run=run, session=session, recorder=RunRecorder(self.sf, run_id), started=time.perf_counter())

    async def _add_message(self, r: _Run, role: E.ChatRole, content: str, metadata: dict) -> uuid.UUID:
        async with self.sf() as s, s.begin():
            msg = await AgentRepository(s).add_message(r.session.session_id, r.run.run_id, role, content, metadata)
        r.messages_added += 1
        return msg.message_id

    async def _finish(self, r: _Run, *, status: E.RunStatus, intent: dict | None, user_msg: uuid.UUID | None,
                      assistant_msg: uuid.UUID | None, error_code: str | None = None,
                      error_message: str | None = None) -> int:
        duration = int((time.perf_counter() - r.started) * 1000)
        u = r.recorder.usage
        async with self.sf() as s, s.begin():
            repo = AgentRepository(s)
            await repo.update_run(
                r.run.run_id, status=status, intent=(intent or {}).get("name"),
                intent_confidence=(intent or {}).get("confidence"), user_message_id=user_msg,
                assistant_message_id=assistant_msg, model=r.recorder.model, llm_calls=r.recorder.llm_calls,
                tool_calls=len(r.recorder.tools_used), input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                cache_read_tokens=u.cache_read_tokens, cache_write_tokens=u.cache_write_tokens,
                policy_ids=r.recorder.policy_ids, error_code=error_code, error_message=error_message,
                finished_at=self._now(), duration_ms=duration,
                provider=r.model.provider if r.model else None, iterations=r.iterations, stop_reason=r.stop_reason,
                cost_usd=r.model.cost_usd(u) if r.model else None)
            await repo.release_run_slot(r.session.session_id, r.run.run_id, intent=(intent or {}).get("name"),
                                        messages_added=r.messages_added, now=self._now())
        AGENT_RUNS.labels(status.value).inc()
        AGENT_RUN_LATENCY.observe(duration / 1000)
        if self.decision_log.enabled:
            pad = r.recorder.scratchpad
            pad.exit.setdefault("stop_reason", r.stop_reason or error_code)
            pad.exit.setdefault("iterations", r.iterations)
            await self.decision_log.write_run(RunEntry(
                run_id=r.run.run_id, started=r.run.started_at, session_id=r.session.session_id,
                trigger=r.run.trigger.value, model=r.recorder.model or (r.model.id if r.model else None),
                request=r.request, status=status.value, scratchpad=pad, llm_calls=r.recorder.llm_calls,
                tool_calls=len(r.recorder.tools_used), input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                duration_ms=duration))
        return duration

    async def _release_after_crash(self, r: _Run, exc: BaseException) -> None:
        # Cancellation means the client went away (Stop in the UI closes the stream): expected, not a crash.
        cancelled = isinstance(exc, asyncio.CancelledError)
        if cancelled:
            log.info("agent_run_cancelled", run_id=str(r.run.run_id))
        else:
            log.exception("agent_run_crashed", run_id=str(r.run.run_id), exc_type=type(exc).__name__)
        try:
            await r.recorder.step(E.StepType.ERROR, "run_cancelled" if cancelled else "run_failed", E.StepStatus.ERROR,
                                  summary="cancelled by the client" if cancelled else type(exc).__name__)
            await self._finish(r, status=E.RunStatus.FAILED, intent=None, user_msg=None, assistant_msg=None,
                               error_code="CLIENT_CANCELLED" if cancelled else "INTERNAL_ERROR",
                               error_message="The customer stopped the reply." if cancelled
                               else "The run failed unexpectedly.")
        except Exception:  # noqa: BLE001
            log.exception("agent_run_cleanup_failed", run_id=str(r.run.run_id))

    def _response(self, r: _Run, *, status: E.RunStatus, reply: str, intent: dict | None, duration: int,
                  pending: AgentPendingAction | None, escalation) -> ChatResponse:
        rec = r.recorder
        base = f"/api/v1/agent/sessions/{r.session.session_id}/actions"
        return ChatResponse(
            run_id=r.run.run_id, session_id=r.session.session_id, status=status.value, reply=reply,
            intent=IntentOut(name=intent["name"], confidence=intent["confidence"], source=intent["source"],
                             order_numbers=intent.get("order_numbers", [])) if intent else None,
            requires_confirmation=ConfirmationRequest(
                action_id=pending.action_id, action_type=pending.action_type.value, order_number=pending.order_number,
                summary=pending.summary, preview=pending.preview, expires_at=pending.expires_at,
                confirm_url=f"{base}/{pending.action_id}/confirm", decline_url=f"{base}/{pending.action_id}/decline",
            ) if pending is not None else None,
            escalation=EscalationOut(ticket_number=escalation.ticket_number, reason=escalation.reason)
            if escalation else None,
            tools_used=[ToolUseSummary(name=t.name, outcome=t.outcome, latency_ms=t.latency_ms) for t in rec.tools_used],
            citations=[Citation(policy_id=p, title=rec.kb_titles.get(p)) for p in rec.policy_ids[:12]],
            usage=UsageOut(llm_calls=rec.llm_calls, input_tokens=rec.usage.input_tokens,
                           output_tokens=rec.usage.output_tokens, cache_read_tokens=rec.usage.cache_read_tokens,
                           cache_write_tokens=rec.usage.cache_write_tokens,
                           cost_usd=r.model.cost_usd(rec.usage) if r.model else None),
            model=r.model.id if r.model else None, iterations=r.iterations, stop_reason=r.stop_reason,
            latency_ms=duration)

    def _actions(self, r: _Run, customer_id: int, now: datetime) -> tuple[ActionManager, str]:
        read_token = self.tokens.issue_agent_token(customer_id, str(r.run.run_id))
        return ActionManager(client=self.client, tokens=self.tokens, session_factory=self.sf, settings=self.s,
                             recorder=r.recorder, run_id=r.run.run_id, session_id=r.session.session_id,
                             customer_id=customer_id, read_token=read_token, now=now), read_token

    # ------------------------------------------------------------------------------ chat ----
    async def chat(self, principal: Principal, req: ChatRequest) -> ChatResponse:
        customer_id = self._resolve_customer(principal, req.customer_id)
        if not self.llm.available:
            raise UpstreamUnavailableError("The assistant is not available right now.", code="AGENT_UNAVAILABLE",
                                           details={"reason": self.llm.unavailable_reason})
        model = self.llm.resolve(req.model)  # 422 MODEL_NOT_AVAILABLE for unknown / disabled / keyless models
        session = await self._session(req.session_id, customer_id)
        now = self._now()

        async with self.sf() as s:
            repo = AgentRepository(s)
            pending = list(await repo.pending_actions(session.session_id, now))
            history, history_rows = await self._load_history(repo, session.session_id)

        # Deterministic confirmation by text: an unambiguous yes/no with exactly one pending action.
        if len(pending) == 1 and guardrails.is_affirmative(req.message):
            return await self._decide(principal, session, pending[0].action_id, confirm=True, user_text=req.message)
        if len(pending) == 1 and guardrails.is_negative(req.message):
            return await self._decide(principal, session, pending[0].action_id, confirm=False, user_text=req.message)

        prior_flags = next((m.metadata_.get("flags", []) for m in reversed(history_rows)
                            if m.role == E.ChatRole.USER), [])

        r = await self._start_run(session, E.RunTrigger.CHAT)
        r.model, r.request = model, req.message
        agent_input = AgentInput(message=req.message, conversation_id=session.session_id, model=model,
                                 customer_id=customer_id, history=history)
        user_msg_id: dict[str, uuid.UUID] = {}
        try:
            actions, read_token = self._actions(r, customer_id, now)
            executor = ToolExecutor(client=self.client, actions=actions, recorder=r.recorder, settings=self.s,
                                    customer_ref=customer_ref(customer_id), read_token=read_token, run_id=r.run.run_id)

            async def persist_user(text: str, meta: dict) -> None:
                user_msg_id["id"] = await self._add_message(r, E.ChatRole.USER, text, {**meta, "model": model.id})

            deps = RunDeps(
                llm=self.llm, model=model, settings=self.s, system_prompt=self.system_prompt,
                tools_schema=self.tools_schema, executor=executor, recorder=r.recorder,
                customer_ref=customer_ref(customer_id), today=now.date().isoformat(), prior_flags=prior_flags,
                pending_summary=pending[0].summary if pending else None, persist_user_message=persist_user,
                allowed_emails={self.s.support_email.lower()})
            try:
                state = await asyncio.wait_for(
                    self.graph.ainvoke({"input": agent_input},
                                       config={"configurable": {"deps": deps},
                                               "recursion_limit": recursion_limit(self.s)}),
                    timeout=self.s.agent_run_timeout_s)
                reply, status = state["reply"], E.RunStatus(state["status"])
                r.stop_reason, error_code = state.get("stop_reason"), state.get("error_code")
                intent = state["intent"].as_dict() if state.get("intent") else None
            except TimeoutError:
                # Exit criterion: wall clock. Answer politely instead of a raw 503 (docs/AGENT_DESIGN.md §8.2).
                await r.recorder.step(E.StepType.ERROR, "run_timeout", E.StepStatus.ERROR,
                                      summary=f"stopped after {self.s.agent_run_timeout_s:.0f}s",
                                      data={"iterations": deps.iterations})
                check = guardrails.check_input(req.message, prior_flags=prior_flags)
                if "id" not in user_msg_id:
                    await persist_user(check.sanitized, {"flags": check.flags})
                reply, status = await asyncio.wait_for(
                    finalize(deps, sanitized_message=check.sanitized, check=check, final_text=None,
                             stop_reason=StopReason.TIMEOUT, error_code="AGENT_TIMEOUT"), timeout=30)
                r.stop_reason, error_code, intent = StopReason.TIMEOUT, "AGENT_TIMEOUT", None
            r.iterations = deps.iterations
            pending_action = executor.pending_action
            meta = {"intent": intent, "citations": r.recorder.policy_ids, "model": model.id,
                    "tools": [t.name for t in r.recorder.tools_used], "stop_reason": r.stop_reason,
                    "action_id": str(pending_action.action_id) if pending_action else None,
                    "escalation": executor.escalation.ticket_number if executor.escalation else None}
            assistant_id = await self._add_message(r, E.ChatRole.ASSISTANT, reply, meta)
            duration = await self._finish(r, status=status, intent=intent, user_msg=user_msg_id.get("id"),
                                          assistant_msg=assistant_id, error_code=error_code)
        except (asyncio.CancelledError, Exception) as exc:
            await self._release_after_crash(r, exc)
            if isinstance(exc, TimeoutError):
                raise UpstreamUnavailableError("The assistant took too long to respond. Please try again.",
                                               code="AGENT_TIMEOUT") from exc
            raise
        self._spawn(self._roll_history(r, model))
        return self._response(r, status=status, reply=reply, intent=intent, duration=duration,
                              pending=pending_action, escalation=executor.escalation)

    # ------------------------------------------------------------------------------ history -
    async def _load_history(self, repo: AgentRepository,
                            session_id: str) -> tuple[ConversationHistory, list[AgentMessage]]:
        """Stored summary + the unsummarized tail (capped by AGENT_HISTORY_MESSAGES), read fresh."""
        fresh = await repo.get_session(session_id)
        through = fresh.summary_through_message_id if fresh else None
        rows = await repo.messages_after(session_id, through, self.s.agent_history_messages)
        history = ConversationHistory(summary=fresh.history_summary if fresh else None,
                                      summarized_turns=fresh.summary_turns if fresh else 0,
                                      turns=group_turns(rows), summary_through_id=through)
        return history, rows

    def _model_from(self, rows: list[AgentMessage]) -> ModelSpec | None:
        for m in reversed(rows):
            model_id = (m.metadata_ or {}).get("model")
            if model_id:
                try:
                    return self.llm.resolve(model_id)
                except Exception:  # noqa: BLE001 - model since disabled: skip the roll
                    return None
        return None

    async def _roll_history(self, r: _Run, model: ModelSpec | None) -> None:
        """Compress trigger 1, after the run: fold all but the last K turns into the rolling summary.

        Off the reply path (Q7), so it adds no latency and a failure never touches a live answer;
        the next message then just reads the stored summary. Turns are read forward from the summary
        cursor in batches of AGENT_HISTORY_MESSAGES, so a backlog left by earlier failed rolls is
        folded oldest first instead of being skipped. Each batch is saved before the next is read.
        """
        session_id = r.session.session_id
        try:
            for _ in range(_MAX_ROLL_BATCHES):
                model = await self._roll_history_batch(r, model)
                if model is None:
                    return
        except Exception:  # noqa: BLE001 - background work must never surface to the customer
            log.exception("history_roll_failed", session_id=session_id)

    async def _roll_history_batch(self, r: _Run, model: ModelSpec | None) -> ModelSpec | None:
        """Fold one batch. Returns the model to keep going with, or None when caught up or stopped."""
        s = self.s
        session_id, keep, batch = r.session.session_id, s.agent_history_verbatim_turns, s.agent_history_messages
        async with self.sf() as db:
            repo = AgentRepository(db)
            fresh = await repo.get_session(session_id)
            if fresh is None:
                return None
            through = fresh.summary_through_message_id
            pending, tail_start = await repo.unsummarized_turns(session_id, through, keep)
            if tail_start is None or fresh.summary_turns + pending <= s.agent_history_turn_limit:
                return None
            rows = await repo.oldest_messages_after(session_id, through, tail_start, batch)
            if model is None:
                model = self._model_from(await repo.recent_messages(session_id, batch))
        history = ConversationHistory(summary=fresh.history_summary, summarized_turns=fresh.summary_turns,
                                      turns=group_turns(rows), summary_through_id=through)
        plan = roll_plan(history, pending_turns=pending, limit=s.agent_history_turn_limit, keep=keep,
                         more=len(rows) >= batch)
        if plan is None or model is None:
            return None
        first, last = history.summarized_turns + 1, plan.new_turn_count
        span = f"turn {last}" if first == last else f"turns {first}-{last}"
        label = f"{span} folded into the summary; last {pending - len(plan.fold)} kept verbatim"
        try:
            res = await summarize(self.llm, model, purpose="summarize_history", system=HISTORY_SYSTEM,
                                  previous=history.summary, body=transcript(plan.fold),
                                  max_tokens=s.agent_summary_max_tokens)
        except SummaryError as exc:
            await r.recorder.step(E.StepType.DECISION, "history_summary_failed", E.StepStatus.ERROR,
                                  summary=f"{exc}: summary not updated; the next message falls back to truncation",
                                  data={"model": model.id})
            await self.decision_log.write_note(r.run.run_id, r.run.started_at, "history summary failed (post-run)",
                                               f"{exc}. The next message keeps the last turns verbatim and "
                                               "truncates older ones; the next roll resumes from the oldest "
                                               "unsummarized turn.")
            return None
        async with self.sf() as db, db.begin():
            repo = AgentRepository(db)
            saved = await repo.save_history_summary(
                session_id, expected_through=through, summary=res.text,
                through_id=plan.through_id, turns=plan.new_turn_count)
            await repo.add_run_usage(r.run.run_id, input_tokens=res.usage.input_tokens + res.usage.cache_read_tokens,
                                     output_tokens=res.usage.output_tokens, cost_usd=model.cost_usd(res.usage))
        await r.recorder.step(E.StepType.DECISION, "history_summary_rolled",
                              E.StepStatus.SUCCESS if saved else E.StepStatus.SKIPPED,
                              summary=label if saved else "another writer updated the summary first; kept theirs",
                              data={"model": model.id, "summary_turns": plan.new_turn_count,
                                    "summary_tokens_est": len(res.text) // 3, "usage": res.usage.__dict__},
                              duration_ms=res.duration_ms)
        if not saved:
            return None
        await self.decision_log.write_note(r.run.run_id, r.run.started_at, "history summary rolled (post-run)",
                                           f"{label} (model {model.id}, {res.duration_ms} ms).")
        return model

    # ------------------------------------------------------------------------------ confirm -
    async def confirm(self, principal: Principal, session_id: str, action_id: uuid.UUID) -> ChatResponse:
        session = await self._owned_session(principal, session_id)
        return await self._decide(principal, session, action_id, confirm=True, user_text=None)

    async def decline(self, principal: Principal, session_id: str, action_id: uuid.UUID) -> ChatResponse:
        session = await self._owned_session(principal, session_id)
        return await self._decide(principal, session, action_id, confirm=False, user_text=None)

    async def _owned_session(self, principal: Principal, session_id: str) -> AgentSession:
        if principal.role is not Role.CUSTOMER or principal.customer_id is None:
            raise ForbiddenError("Only the customer can confirm their own actions.", code="CUSTOMER_TOKEN_REQUIRED")
        async with self.sf() as s:
            session = await AgentRepository(s).get_session(session_id)
        if session is None or session.customer_id != principal.customer_id:
            raise NotFoundError("Session not found.", code="SESSION_NOT_FOUND")
        return session

    async def _decide(self, principal: Principal, session: AgentSession, action_id: uuid.UUID, *, confirm: bool,
                      user_text: str | None) -> ChatResponse:
        now = self._now()
        async with self.sf() as s, s.begin():
            action = await AgentRepository(s).get_action(action_id, for_update=True)
            if action is None or action.session_id != session.session_id:
                raise NotFoundError("Action not found.", code="ACTION_NOT_FOUND")
            if action.status is E.PendingActionStatus.PENDING and action.expires_at <= now:
                action.status, action.decided_at = E.PendingActionStatus.EXPIRED, now
                expired = True
            else:
                expired = False
        if expired:
            raise ConflictError("This confirmation has expired. Ask the assistant to prepare it again.",
                                code="ACTION_EXPIRED")
        if action.status is not E.PendingActionStatus.PENDING:
            raise ConflictError(f"This action is already {action.status.value}.", code="ACTION_NOT_PENDING")

        r = await self._start_run(session, E.RunTrigger.CONFIRMATION)
        try:
            text = user_text or ("[Confirmed: " if confirm else "[Declined: ") + action.summary[:200] + "]"
            r.request = text
            r.recorder.scratchpad.request_name = "confirm_action" if confirm else "decline_action"
            user_id = await self._add_message(r, E.ChatRole.USER, guardrails.check_input(text).sanitized,
                                              {"action_id": str(action_id), "decision": "confirm" if confirm else "decline"})
            await r.recorder.step(E.StepType.CONFIRMATION, "customer_confirmed" if confirm else "customer_declined",
                                  summary=action.summary,
                                  data={"action_id": str(action_id), "action_type": action.action_type.value,
                                        "channel": "text" if user_text else "button"})
            escalation = None
            if confirm:
                manager, read_token = self._actions(r, session.customer_id, now)
                outcome = await manager.execute(action)
                reply = outcome.reply
                new_status = E.PendingActionStatus.EXECUTED if outcome.ok else E.PendingActionStatus.FAILED
                result = outcome.result
                if outcome.infra_failure:
                    executor = ToolExecutor(client=self.client, actions=manager, recorder=r.recorder, settings=self.s,
                                            customer_ref=customer_ref(session.customer_id), read_token=read_token,
                                            run_id=r.run.run_id)
                    escalation = await executor.escalate(
                        reason=f"Confirmed {action.action_type.value} on {action.order_number} could not be completed (GUARD-001)",
                        summary=action.summary, category="other", policy_id="GUARD-001")
                    if escalation:
                        reply += (f" I've passed it to a teammate (ticket {escalation.ticket_number}) so it's handled "
                                  f"without you repeating anything; expect an update within {self.s.support_sla}.")
                run_status = (E.RunStatus.ESCALATED if escalation else
                              E.RunStatus.COMPLETED if outcome.ok else E.RunStatus.FAILED)
            else:
                reply = "Understood. I have not made any changes. Is there anything else I can help you with?"
                new_status, result, run_status = E.PendingActionStatus.DECLINED, None, E.RunStatus.COMPLETED
            async with self.sf() as s, s.begin():
                a = await AgentRepository(s).get_action(action_id, for_update=True)
                a.status, a.decided_at, a.result = new_status, self._now(), result
            await r.recorder.step(E.StepType.RESPONSE, "final_response", summary=reply[:300],
                                  data={"status": run_status.value, "action_status": new_status.value})
            assistant_id = await self._add_message(r, E.ChatRole.ASSISTANT, reply,
                                                   {"action_id": str(action_id), "action_status": new_status.value})
            duration = await self._finish(r, status=run_status, intent=None, user_msg=user_id,
                                          assistant_msg=assistant_id,
                                          error_code=None if run_status is not E.RunStatus.FAILED else "ACTION_FAILED")
        except Exception as exc:
            await self._release_after_crash(r, exc)
            raise
        self._spawn(self._roll_history(r, None))
        return self._response(r, status=run_status, reply=reply, intent=None, duration=duration, pending=None,
                              escalation=escalation)
