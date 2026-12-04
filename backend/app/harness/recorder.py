"""Run recorder: persists structured execution events (never chain-of-thought) as they happen.

Each event is written in its own short transaction so traces are visible while a run is in
flight and survive a failed run. Everything stored passes through :func:`redact`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.core.metrics import TOOL_CALLS
from app.core.redaction import redact
from app.domain import enums as E
from app.harness.gateway import Usage
from app.harness.scratchpad import Scratchpad
from app.models import AgentRunStep, AgentToolInvocation
from app.repositories.agent import AgentRepository

log = get_logger(__name__)


@dataclass
class ToolUseRecord:
    name: str
    outcome: str
    latency_ms: int | None


@dataclass
class RunRecorder:
    session_factory: async_sessionmaker[AsyncSession]
    run_id: uuid.UUID
    seq: int = 0
    usage: Usage = field(default_factory=Usage)
    llm_calls: int = 0
    tools_used: list[ToolUseRecord] = field(default_factory=list)
    policy_ids: list[str] = field(default_factory=list)
    kb_titles: dict[str, str] = field(default_factory=dict)
    model: str | None = None
    # Second sink: every step is also a scratchpad decision, which the decision log renders.
    scratchpad: Scratchpad = field(default_factory=Scratchpad)

    def cite(self, *policy_ids: str) -> None:
        for pid in policy_ids:
            if pid and pid not in self.policy_ids:
                self.policy_ids.append(pid)

    async def step(self, step_type: E.StepType, name: str, status: E.StepStatus = E.StepStatus.SUCCESS, *,
                   summary: str | None = None, data: dict[str, Any] | None = None,
                   duration_ms: int | None = None) -> uuid.UUID:
        self.seq += 1
        step_id = uuid.uuid4()
        self.scratchpad.decide(step_type.value, name, status.value, summary or "")
        try:
            async with self.session_factory() as s, s.begin():
                AgentRepository(s).add_step(AgentRunStep(
                    step_id=step_id, run_id=self.run_id, seq=self.seq, step_type=step_type, name=name,
                    status=status, summary=(summary or "")[:1000] or None, data=redact(data or {}),
                    duration_ms=duration_ms))
        except Exception:  # noqa: BLE001 - tracing must never break the conversation
            log.exception("trace_write_failed", step=name)
        return step_id

    async def tool(self, *, step_id: uuid.UUID | None, tool_name: str, tool_call_id: str | None,
                   method: str | None, route: str | None, args: dict[str, Any], status: int | None,
                   outcome: E.ToolOutcome, error_code: str | None, attempts: int, latency_ms: int | None,
                   response_bytes: int | None, response_summary: dict[str, Any]) -> None:
        self.tools_used.append(ToolUseRecord(tool_name, outcome.value, latency_ms))
        TOOL_CALLS.labels(tool_name, outcome.value).inc()
        try:
            async with self.session_factory() as s, s.begin():
                AgentRepository(s).add_tool_invocation(AgentToolInvocation(
                    run_id=self.run_id, step_id=step_id, tool_name=tool_name, tool_call_id=tool_call_id,
                    http_method=method, http_route=route, request_args=redact(args), http_status=status,
                    outcome=outcome, error_code=error_code, attempts=attempts, latency_ms=latency_ms,
                    response_bytes=response_bytes, response_summary=redact(response_summary)))
        except Exception:  # noqa: BLE001
            log.exception("tool_trace_write_failed", tool=tool_name)


def summarize_response(data: Any) -> dict[str, Any]:
    """Shape-only summary for traces: decision fields kept, everything else reduced to keys/counts."""
    if not isinstance(data, dict):
        return {"type": type(data).__name__, "length": len(data) if isinstance(data, list) else None}
    keep = ("verdict", "eligible", "policy_ids", "requires_human_approval", "agent_can_approve", "status",
            "order_status", "outcome", "days_late", "split_shipment", "total", "ticket_number", "rma_number",
            "escalated", "refund_outcome", "error")
    out: dict[str, Any] = {k: data[k] for k in keep if k in data}
    out["keys"] = sorted(data)[:40]
    for k, v in data.items():
        if isinstance(v, list):
            out[f"{k}_count"] = len(v)
    return out
