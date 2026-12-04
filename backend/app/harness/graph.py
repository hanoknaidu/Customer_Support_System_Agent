"""The harness loop (ReAct) as a LangGraph graph. See docs/AGENT_DESIGN.md §8.

    START -> guard -> prepare -> agent <-> tools
                                   |
                                   v
                                finalize -> END

Input: one :class:`~app.harness.contract.AgentInput` (question, conversation ID, model, customer,
history) built by the API layer. Harness additions (docs/AGENT_HARNESS_PLAN.md):

* guard     deterministic input guardrails; persists the *sanitized* user message.
* prepare   heuristic intent label (analytics only), the chat-history plan (verbatim, or summary +
            last K turns: compress trigger 1) and the run's canonical message list.
* agent     compress trigger 2 (tool results over budget), then REASON: one call to the selected model.
* tools     ACT + OBSERVE: run every tool call of the turn concurrently, append all results.
* finalize  enforce mandatory escalations, compose stop messages, scrub the reply.

One iteration = one model call plus the tools it requests. Exit criteria:

    completed          the model answered without tool calls (done, a question, or a confirmation ask)
    max_iterations     AGENT_MAX_ITERATIONS (10) model calls used; the 10th turn's tool calls are not run
    model_unavailable  the selected model failed after retries (no fallback to another model)
    refused            the model refused
    invalid_response   empty or truncated reply
    timeout            wall clock above AGENT_RUN_TIMEOUT_S (handled by AgentService)

Tool errors are observations, not exits. The compiled graph is stateless; per-run dependencies
arrive via ``config`` and conversation state lives in our own tables (no checkpointer). Every
recorder step is also written to the run's scratchpad, which the decision log renders.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.core.config import Settings
from app.core.logging import get_logger
from app.domain import enums as E
from app.harness import guardrails
from app.harness.context.compaction import compact_if_needed
from app.harness.context.history import HistoryPlan, plan_history
from app.harness.contract import AgentInput
from app.harness.gateway import LLMClient, LLMError, ModelSpec
from app.harness.intent import IntentResult, heuristic_intent
from app.harness.prompts import LAST_STEP_NOTE, run_context
from app.harness.recorder import RunRecorder
from app.harness.tools.executor import ToolExecutor

log = get_logger(__name__)


class StopReason:
    COMPLETED = "completed"
    MAX_ITERATIONS = "max_iterations"
    MODEL_UNAVAILABLE = "model_unavailable"
    REFUSED = "refused"
    INVALID_RESPONSE = "invalid_response"
    TIMEOUT = "timeout"


class AgentState(TypedDict, total=False):
    input: AgentInput
    sanitized_message: str
    history_plan: HistoryPlan
    check: guardrails.InputCheck
    intent: IntentResult
    messages: list[dict[str, Any]]
    tool_uses: list[dict[str, Any]]
    iterations: int
    final_text: str | None
    stop_reason: str
    error_code: str | None
    status: str
    reply: str


@dataclass
class RunDeps:
    llm: LLMClient
    model: ModelSpec
    settings: Settings
    system_prompt: str
    tools_schema: list[dict[str, Any]]
    executor: ToolExecutor
    recorder: RunRecorder
    customer_ref: str
    today: str
    prior_flags: list[str]
    pending_summary: str | None
    persist_user_message: Callable[[str, dict[str, Any]], Awaitable[None]]
    allowed_emails: set[str] = field(default_factory=set)
    iterations: int = 0  # mirrored here so a timeout can report progress


def _deps(config: RunnableConfig) -> RunDeps:
    return config["configurable"]["deps"]


# ------------------------------------------------------------------------------ messages ----


def max_iterations_message(settings: Settings, limit: int) -> str:
    return (f"I apologize, but something went wrong on our side while I was working on your request. I reached my "
            f"limit of {limit} steps and have stopped here rather than give you an incomplete answer. Please try "
            f"again, or rephrase your request with your order number. You may also contact our team at "
            f"{settings.support_email}.")


def timeout_message(settings: Settings) -> str:
    return ("I apologize, but your request took longer than expected and I have stopped working on it. Please try "
            f"again in a moment. You may also contact our team at {settings.support_email}.")


def model_unavailable_message(settings: Settings, model: ModelSpec) -> str:
    return (f"I apologize, but the selected model ({model.label}) is unavailable right now. Please choose another "
            f"model and send your message again, or contact our team at {settings.support_email}.")


# ------------------------------------------------------------------------------ nodes ------


async def guard_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    d = _deps(config)
    start = time.perf_counter()
    check = guardrails.check_input(state["input"].message, prior_flags=d.prior_flags)
    await d.persist_user_message(check.sanitized, {"flags": check.flags})
    status = E.StepStatus.BLOCKED if "prompt_injection" in check.flags else E.StepStatus.SUCCESS
    await d.recorder.step(
        E.StepType.GUARDRAIL, "input_guardrails", status,
        summary=", ".join(check.flags) or "no issues",
        data={"flags": check.flags, "mandatory_escalation": check.escalation.reason if check.escalation else None},
        duration_ms=int((time.perf_counter() - start) * 1000))
    return {"check": check, "sanitized_message": check.sanitized}


async def prepare_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    d = _deps(config)
    s = d.settings
    pad = d.recorder.scratchpad
    intent = heuristic_intent(state["sanitized_message"])
    pad.request_name = intent.intent.value
    pad.see_orders(*intent.order_numbers)
    await d.recorder.step(E.StepType.INTENT, "label_intent", summary=f"{intent.intent.value} (heuristic)",
                          data=intent.as_dict())
    plan = plan_history(state["input"].history, limit=s.agent_history_turn_limit, keep=s.agent_history_verbatim_turns)
    await d.recorder.step(E.StepType.DECISION, "history_context",
                          E.StepStatus.SUCCESS if plan.mode != "truncated" else E.StepStatus.SKIPPED,
                          summary=plan.describe(),
                          data={"mode": plan.mode, "prior_turns": plan.total_prior_turns,
                                "verbatim_turns": plan.verbatim_turns, "dropped_turns": plan.dropped_turns,
                                "summary_included": plan.summary is not None and plan.mode != "verbatim"})
    check = state["check"]
    context = run_context(
        customer_ref=d.customer_ref, today=d.today, order_numbers=intent.order_numbers, flags=check.flags,
        notes=check.notes, escalation_reason=check.escalation.reason if check.escalation else None,
        pending_action=d.pending_summary,
        conversation_summary=plan.summary if plan.mode != "verbatim" else None)
    messages: list[dict[str, Any]] = [*plan.messages, {"role": "user", "content": state["sanitized_message"]},
                                      {"role": "context", "content": context}]
    return {"intent": intent, "history_plan": plan, "messages": messages, "iterations": 0, "tool_uses": []}


async def agent_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """REASON: one model call. Decides whether the loop continues (tool calls) or exits."""
    d = _deps(config)
    s = d.settings
    limit = s.agent_max_iterations
    iteration = state["iterations"] + 1
    messages = await _compact_tool_results(d, state["messages"], iteration)
    call_messages = messages
    if iteration == limit:  # tell the model this is its last step, so it answers with what it has
        call_messages = [*messages, {"role": "context", "content": LAST_STEP_NOTE}]
    start = time.perf_counter()
    try:
        resp = await d.llm.complete(model=d.model, purpose="agent", system=d.system_prompt, messages=call_messages,
                                    tools=d.tools_schema, max_tokens=s.llm_max_tokens, effort=s.llm_effort)
    except LLMError as exc:
        await d.recorder.step(E.StepType.ERROR, "llm_unavailable", E.StepStatus.ERROR, summary=exc.code,
                              data={"model": d.model.id, "iteration": iteration},
                              duration_ms=int((time.perf_counter() - start) * 1000))
        return {"messages": messages, "final_text": None, "error_code": exc.code, "tool_uses": [],
                "iterations": iteration, "stop_reason": StopReason.MODEL_UNAVAILABLE}

    d.iterations = iteration
    d.recorder.usage.add(resp.usage)
    d.recorder.llm_calls += 1
    d.recorder.model = resp.model or d.model.id
    names = [t["name"] for t in resp.tool_uses]
    await d.recorder.step(
        E.StepType.LLM_CALL, f"iteration_{iteration}", E.StepStatus.SUCCESS,
        summary=f"stop_reason={resp.stop_reason}" + (f"; tools: {', '.join(names)}" if names else ""),
        data={"stop_reason": resp.stop_reason, "model": resp.model, "provider": resp.provider, "tool_calls": names,
              "usage": resp.usage.__dict__, "request_id": resp.request_id, "iteration": iteration},
        duration_ms=int((time.perf_counter() - start) * 1000))
    assistant = {"role": "assistant", "content": resp.text, "tool_calls": resp.tool_uses, "provider": resp.provider,
                 "raw": resp.raw_content}
    messages = [*messages, assistant]
    base = {"messages": messages, "iterations": iteration}

    if resp.tool_uses and resp.stop_reason != "refusal":
        if iteration >= limit:  # the limit is reached: these calls are not executed
            await d.recorder.step(E.StepType.GUARDRAIL, "max_iterations_reached", E.StepStatus.BLOCKED,
                                  summary=f"{limit} model calls used; {len(names)} requested tool call(s) not run",
                                  data={"limit": limit, "unexecuted_tools": names})
            return {**base, "tool_uses": [], "final_text": None, "stop_reason": StopReason.MAX_ITERATIONS,
                    "error_code": "MAX_ITERATIONS"}
        await d.recorder.step(E.StepType.DECISION, "tool_selection", summary="Selected: " + ", ".join(names),
                              data={"tools": names, "iteration": iteration})
        return {**base, "tool_uses": resp.tool_uses}
    if resp.stop_reason == "refusal":
        return {**base, "tool_uses": [], "final_text": None, "error_code": "LLM_REFUSAL",
                "stop_reason": StopReason.REFUSED}
    if not resp.text.strip():
        return {**base, "tool_uses": [], "final_text": None, "stop_reason": StopReason.INVALID_RESPONSE,
                "error_code": "LLM_MAX_TOKENS" if resp.stop_reason == "max_tokens" else "LLM_EMPTY_RESPONSE"}
    return {**base, "tool_uses": [], "final_text": resp.text.strip(), "stop_reason": StopReason.COMPLETED}


async def _compact_tool_results(d: RunDeps, messages: list[dict[str, Any]], iteration: int) -> list[dict[str, Any]]:
    """Compress trigger 2: keep tool definitions + results under their share of the working budget."""
    s = d.settings
    start = time.perf_counter()
    compacted, event = await compact_if_needed(
        messages, tools_schema=d.tools_schema, llm=d.llm, model=d.model, context_budget=s.agent_context_budget_tokens,
        share=s.agent_tool_budget_share, max_tokens=s.agent_summary_max_tokens)
    if event is None:
        return messages
    if event.usage is not None:
        d.recorder.usage.add(event.usage)
        d.recorder.llm_calls += 1  # a real model call (cost), but not a ReAct iteration
    data = {**event.__dict__, "usage": event.usage.__dict__ if event.usage else None, "iteration": iteration}
    d.recorder.scratchpad.compression_events.append({"trigger": "tool_results", **data})
    if event.results_compacted == 0:
        await d.recorder.step(E.StepType.DECISION, "tool_budget_exceeded", E.StepStatus.SKIPPED,
                              summary=f"tool context {event.before_tokens} > budget {event.budget} tokens, but only "
                                      "the latest results remain (never compacted)", data=data)
    else:
        await d.recorder.step(
            E.StepType.DECISION, "tool_results_compacted", E.StepStatus.SUCCESS,
            summary=f"tool context {event.before_tokens} > budget {event.budget} tokens: compacted "
                    f"{event.results_compacted} older result(s) -> {event.after_tokens} tokens; digest by "
                    f"{event.digest_source}" + (f" ({event.error})" if event.error else ""),
            data=data, duration_ms=int((time.perf_counter() - start) * 1000))
    return compacted


async def tools_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """ACT + OBSERVE: run the turn's tool calls concurrently; all results go back in one message."""
    d = _deps(config)
    results = await asyncio.gather(*(d.executor.run(tu) for tu in state["tool_uses"]))
    for tu, result in zip(state["tool_uses"], results, strict=True):
        d.recorder.scratchpad.observe_tool(tu, result)
    return {"messages": [*state["messages"], {"role": "tool", "results": list(results)}], "tool_uses": []}


async def finalize(d: RunDeps, *, sanitized_message: str, check: guardrails.InputCheck | None,
                   final_text: str | None, stop_reason: str, error_code: str | None) -> tuple[str, E.RunStatus]:
    """Compose the reply for any exit, enforce mandatory escalations, scrub. Shared with the timeout path."""
    ex = d.executor
    s = d.settings
    customer_msg = f"Customer message: {sanitized_message[:1500]}"
    text = final_text

    if text is None:
        if stop_reason == StopReason.REFUSED:
            text = (f"I am not able to help with that request here. If you need help with an order, I would be glad "
                    f"to look into it, or you can reach our team at {s.support_email}.")
        elif stop_reason == StopReason.MODEL_UNAVAILABLE:
            text = model_unavailable_message(s, d.model)  # the user can pick another model: no ticket by default
        elif stop_reason in (StopReason.MAX_ITERATIONS, StopReason.TIMEOUT):
            text = (max_iterations_message(s, s.agent_max_iterations) if stop_reason == StopReason.MAX_ITERATIONS
                    else timeout_message(s))
            if ex.pending_action is None and ex.escalation is None:
                await ex.escalate(reason=f"Agent stopped ({stop_reason}) before answering (GUARD-001)",
                                  summary=customer_msg, category="other", policy_id="GUARD-001")
        else:
            text = ("I apologize, but I am having trouble on my side right now and do not want to give you an "
                    "incorrect answer.")
            if ex.escalation is None:
                await ex.escalate(reason=f"Assistant error ({error_code}) - customer needs follow-up (GUARD-001)",
                                  summary=customer_msg, category="other", policy_id="GUARD-001")

    if check is not None and check.escalation and ex.escalation is None:
        e = check.escalation
        await ex.escalate(reason=e.reason, summary=customer_msg, category=e.category, policy_id=e.policy_id,
                          priority=e.priority)
        await d.recorder.step(E.StepType.ESCALATION, "mandatory_escalation_enforced",
                              summary=f"{e.reason}: model did not escalate; platform escalated",
                              data={"policy_id": e.policy_id, "ticket": ex.escalation.ticket_number if ex.escalation else None})
    elif (ex.infra_failures and ex.escalation is None and ex.pending_action is None
          and stop_reason == StopReason.COMPLETED):
        await ex.escalate(reason="Tool failure blocked a verified answer (GUARD-001)", summary=customer_msg,
                          category="other", policy_id="GUARD-001")
        await d.recorder.step(E.StepType.ESCALATION, "tool_failure_escalation",
                              summary="A tool failed during the run; platform escalated (GUARD-001)")

    if ex.pending_action is not None and final_text is None:
        text += f" An action is prepared and still needs your confirmation: {ex.pending_action.summary}"
    if ex.escalation and ex.escalation.ticket_number not in text:
        text += (f"\n\nI have passed this to a teammate (ticket {ex.escalation.ticket_number}) with everything so far, "
                 f"so you will not need to repeat yourself. You will hear back within {s.support_sla}.")
    reply = guardrails.check_output(text, allowed_emails=d.allowed_emails)

    if ex.pending_action is not None:
        status = E.RunStatus.AWAITING_CONFIRMATION
    elif ex.escalation is not None:
        status = E.RunStatus.ESCALATED
    elif final_text is None:
        status = E.RunStatus.FAILED
    else:
        status = E.RunStatus.COMPLETED
    d.recorder.scratchpad.exit = {"stop_reason": stop_reason, "iterations": d.iterations, "status": status.value}
    await d.recorder.step(E.StepType.RESPONSE, "final_response", summary=reply[:300],
                          data={"status": status.value, "stop_reason": stop_reason, "iterations": d.iterations,
                                "length": len(reply), "policy_ids": d.recorder.policy_ids, "scrubbed": reply != text})
    return reply, status


async def finalize_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    d = _deps(config)
    reply, status = await finalize(d, sanitized_message=state["sanitized_message"], check=state.get("check"),
                                   final_text=state.get("final_text"),
                                   stop_reason=state.get("stop_reason") or StopReason.INVALID_RESPONSE,
                                   error_code=state.get("error_code"))
    return {"reply": reply, "status": status.value}


def _route_after_agent(state: AgentState) -> str:
    return "tools" if state.get("tool_uses") else "finalize"


def build_graph():
    g = StateGraph(AgentState)
    g.add_node("guard", guard_node)
    g.add_node("prepare", prepare_node)
    g.add_node("agent", agent_node)
    g.add_node("tools", tools_node)
    g.add_node("finalize", finalize_node)
    g.add_edge(START, "guard")
    g.add_edge("guard", "prepare")
    g.add_edge("prepare", "agent")
    g.add_conditional_edges("agent", _route_after_agent, {"tools": "tools", "finalize": "finalize"})
    g.add_edge("tools", "agent")
    g.add_edge("finalize", END)
    return g.compile()


def recursion_limit(settings: Settings) -> int:
    """LangGraph super-steps: guard + prepare + finalize + 2 per iteration (agent, tools), with margin."""
    return 2 * settings.agent_max_iterations + 10
