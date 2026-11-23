"""LangGraph orchestration of one agent run.

    START -> guard -> classify -> agent <-> tools
                                   |
                                   v
                                finalize -> END

* guard     deterministic input guardrails; persists the *sanitized* user message.
* classify  structured-output intent classification (LLM, heuristic fallback).
* agent     one model turn with the tool catalog; routes to tools or finalize.
* tools     executes all tool_use blocks of the turn concurrently; one user message of results.
* finalize  output guardrails + enforcement of mandatory escalations and tool-failure handoffs.

The compiled graph is stateless and shared; per-run dependencies arrive via ``config``. Conversation
state lives in our own tables, so no LangGraph checkpointer is needed and any replica can serve
any turn.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.agent import guardrails
from app.agent.intent import IntentResult, classify_intent
from app.agent.llm import LLMClient, LLMError
from app.agent.prompts import run_context
from app.agent.recorder import RunRecorder
from app.agent.tools.executor import ToolExecutor
from app.core.config import Settings
from app.core.logging import get_logger
from app.domain import enums as E

log = get_logger(__name__)


class AgentState(TypedDict, total=False):
    user_message: str
    sanitized_message: str
    history: list[dict[str, str]]
    check: guardrails.InputCheck
    intent: IntentResult
    messages: list[dict[str, Any]]
    tool_uses: list[dict[str, Any]]
    rounds: int
    final_text: str | None
    error_code: str | None
    status: str
    reply: str


@dataclass
class RunDeps:
    llm: LLMClient
    settings: Settings
    system_prompt: str
    tools_schema: list[dict[str, Any]]
    executor: ToolExecutor
    recorder: RunRecorder
    customer_ref: str
    first_name: str
    today: str
    prior_flags: list[str]
    pending_summary: str | None
    persist_user_message: Callable[[str, dict[str, Any]], Awaitable[None]]
    allowed_emails: set[str] = field(default_factory=set)


def _deps(config: RunnableConfig) -> RunDeps:
    return config["configurable"]["deps"]


# ------------------------------------------------------------------------------ nodes ------


async def guard_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    d = _deps(config)
    start = time.perf_counter()
    check = guardrails.check_input(state["user_message"], prior_flags=d.prior_flags)
    await d.persist_user_message(check.sanitized, {"flags": check.flags})
    status = E.StepStatus.BLOCKED if "prompt_injection" in check.flags else E.StepStatus.SUCCESS
    await d.recorder.step(
        E.StepType.GUARDRAIL, "input_guardrails", status,
        summary=", ".join(check.flags) or "no issues",
        data={"flags": check.flags, "mandatory_escalation": check.escalation.reason if check.escalation else None},
        duration_ms=int((time.perf_counter() - start) * 1000))
    return {"check": check, "sanitized_message": check.sanitized}


async def classify_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    d = _deps(config)
    start = time.perf_counter()
    s = d.settings
    result, resp, err = await classify_intent(d.llm, message=state["sanitized_message"], history=state["history"],
                                              model=s.llm_classifier_model, effort=s.llm_classifier_effort,
                                              max_tokens=s.llm_classifier_max_tokens)
    if resp is not None:
        d.recorder.usage.add(resp.usage)
        d.recorder.llm_calls += 1
    await d.recorder.step(
        E.StepType.INTENT, "classify_intent", E.StepStatus.SUCCESS if err is None else E.StepStatus.ERROR,
        summary=f"{result.intent.value} ({result.confidence:.2f}, {result.source})",
        data={**result.as_dict(), "fallback_reason": err}, duration_ms=int((time.perf_counter() - start) * 1000))
    check = state["check"]
    context = run_context(
        customer_ref=d.customer_ref, first_name=d.first_name, today=d.today, intent=result.as_dict(),
        flags=check.flags, notes=check.notes, escalation_reason=check.escalation.reason if check.escalation else None,
        pending_action=d.pending_summary)
    messages: list[dict[str, Any]] = [*state["history"]]
    if d.settings.llm_system_messages:
        messages += [{"role": "user", "content": state["sanitized_message"]}, {"role": "system", "content": context}]
    else:
        messages.append({"role": "user", "content": [
            {"type": "text", "text": f"<platform_context>\n{context}\n</platform_context>"},
            {"type": "text", "text": state["sanitized_message"]}]})
    return {"intent": result, "messages": messages, "rounds": 0, "tool_uses": []}


async def agent_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    d = _deps(config)
    s = d.settings
    force_answer = state["rounds"] >= s.agent_max_tool_rounds or d.executor.calls >= s.agent_max_tool_calls
    start = time.perf_counter()
    try:
        resp = await d.llm.complete(purpose="agent", system=d.system_prompt, messages=state["messages"],
                                    tools=d.tools_schema, max_tokens=s.llm_max_tokens, effort=s.llm_effort,
                                    tool_choice_none=force_answer)
    except LLMError as exc:
        await d.recorder.step(E.StepType.ERROR, "llm_unavailable", E.StepStatus.ERROR, summary=exc.code,
                              duration_ms=int((time.perf_counter() - start) * 1000))
        return {"final_text": None, "error_code": exc.code, "tool_uses": []}

    d.recorder.usage.add(resp.usage)
    d.recorder.llm_calls += 1
    d.recorder.model = resp.model
    names = [t["name"] for t in resp.tool_uses]
    await d.recorder.step(
        E.StepType.LLM_CALL, f"agent_turn_{state['rounds'] + 1}", E.StepStatus.SUCCESS,
        summary=f"stop_reason={resp.stop_reason}" + (f"; tools: {', '.join(names)}" if names else ""),
        data={"stop_reason": resp.stop_reason, "model": resp.model, "tool_calls": names,
              "forced_answer": force_answer, "usage": resp.usage.__dict__, "request_id": resp.request_id},
        duration_ms=int((time.perf_counter() - start) * 1000))
    messages = [*state["messages"], {"role": "assistant", "content": resp.raw_content}]

    if resp.stop_reason == "tool_use" and resp.tool_uses and not force_answer:
        await d.recorder.step(E.StepType.DECISION, "tool_selection", summary="Selected: " + ", ".join(names),
                              data={"tools": names, "round": state["rounds"] + 1})
        return {"messages": messages, "tool_uses": resp.tool_uses}
    if resp.stop_reason == "refusal":
        return {"messages": messages, "tool_uses": [], "final_text": None, "error_code": "LLM_REFUSAL"}
    if not resp.text.strip():
        return {"messages": messages, "tool_uses": [], "final_text": None,
                "error_code": "LLM_EMPTY_RESPONSE" if resp.stop_reason != "max_tokens" else "LLM_MAX_TOKENS"}
    return {"messages": messages, "tool_uses": [], "final_text": resp.text.strip()}


async def tools_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    d = _deps(config)
    results = await asyncio.gather(*(d.executor.run(tu) for tu in state["tool_uses"]))
    # All tool_result blocks go back in ONE user message (keeps parallel tool use working).
    return {"messages": [*state["messages"], {"role": "user", "content": list(results)}], "tool_uses": [],
            "rounds": state["rounds"] + 1}


async def finalize_node(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    d = _deps(config)
    ex = d.executor
    check = state["check"]
    sla = d.settings.support_sla
    text = state.get("final_text")
    error = state.get("error_code")

    if text is None:
        if error == "LLM_REFUSAL":
            text = (f"I'm not able to help with that request here. If you need help with an order, I'm happy to look "
                    f"into it, or you can reach our team at {d.settings.support_email}.")
        else:
            text = "I'm sorry - I'm having trouble on my side right now and don't want to give you a wrong answer."
            if ex.escalation is None:
                await ex.escalate(reason=f"Assistant unavailable ({error}) - customer needs follow-up (GUARD-001)",
                                  summary=f"Customer message: {state['sanitized_message'][:1500]}",
                                  category="other", policy_id="GUARD-001")

    if check.escalation and ex.escalation is None:
        e = check.escalation
        await ex.escalate(reason=e.reason, summary=f"Customer message: {state['sanitized_message'][:1500]}",
                          category=e.category, policy_id=e.policy_id, priority=e.priority)
        await d.recorder.step(E.StepType.ESCALATION, "mandatory_escalation_enforced",
                              summary=f"{e.reason}: model did not escalate; platform escalated",
                              data={"policy_id": e.policy_id, "ticket": ex.escalation.ticket_number if ex.escalation else None})
    elif ex.infra_failures and ex.escalation is None and ex.pending_action is None:
        await ex.escalate(reason="Tool failure blocked a verified answer (GUARD-001)",
                          summary=f"Customer message: {state['sanitized_message'][:1500]}",
                          category="other", policy_id="GUARD-001")
        await d.recorder.step(E.StepType.ESCALATION, "tool_failure_escalation",
                              summary="A tool failed during the run; platform escalated (GUARD-001)")

    if ex.escalation and ex.escalation.ticket_number not in text:
        text += (f"\n\nI've passed this to a teammate (ticket {ex.escalation.ticket_number}) with everything so far, "
                 f"so you won't need to repeat yourself. You'll hear back within {sla}.")
    reply = guardrails.check_output(text, allowed_emails=d.allowed_emails)

    if ex.pending_action is not None:
        status = E.RunStatus.AWAITING_CONFIRMATION
    elif ex.escalation is not None:
        status = E.RunStatus.ESCALATED
    elif error is not None and state.get("final_text") is None:
        status = E.RunStatus.FAILED
    else:
        status = E.RunStatus.COMPLETED
    await d.recorder.step(E.StepType.RESPONSE, "final_response", summary=reply[:300],
                          data={"status": status.value, "length": len(reply), "policy_ids": d.recorder.policy_ids,
                                "scrubbed": reply != text})
    return {"reply": reply, "status": status.value}


def _route_after_agent(state: AgentState) -> str:
    return "tools" if state.get("tool_uses") else "finalize"


def build_graph():
    g = StateGraph(AgentState)
    g.add_node("guard", guard_node)
    g.add_node("classify", classify_node)
    g.add_node("agent", agent_node)
    g.add_node("tools", tools_node)
    g.add_node("finalize", finalize_node)
    g.add_edge(START, "guard")
    g.add_edge("guard", "classify")
    g.add_edge("classify", "agent")
    g.add_conditional_edges("agent", _route_after_agent, {"tools": "tools", "finalize": "finalize"})
    g.add_edge("tools", "agent")
    g.add_edge("finalize", END)
    return g.compile()
