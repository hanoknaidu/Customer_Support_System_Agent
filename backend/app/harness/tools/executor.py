"""Executes the model's tool calls: validate -> budget -> dispatch (fan-out) -> trace -> canonical result.

Results are provider-neutral ``{"tool_call_id", "name", "content", "is_error"}`` dicts; the gateway
adapter turns them into Anthropic ``tool_result`` blocks or OpenAI ``function_call_output`` items.
Tool errors are observations, not exits: the model sees them and can recover.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.core.config import Settings
from app.domain import enums as E
from app.harness.actions import ActionManager
from app.harness.recorder import RunRecorder, ToolUseRecord, summarize_response
from app.harness.tools.client import ToolApiClient, ToolHttpResult
from app.harness.tools.registry import TOOLS_BY_NAME, HttpCall, ToolSpec

MAX_RESULT_CHARS = 14_000
_INFRA = (E.ToolOutcome.SERVER_ERROR, E.ToolOutcome.TIMEOUT, E.ToolOutcome.CIRCUIT_OPEN)
_INFRA_HINT = "The system is unavailable. Apologize, don't guess, and escalate (GUARD-001)."


@dataclass
class EscalationRecord:
    ticket_number: str
    reason: str


@dataclass
class ToolExecutor:
    client: ToolApiClient
    actions: ActionManager
    recorder: RunRecorder
    settings: Settings
    customer_ref: str
    read_token: str
    run_id: uuid.UUID
    calls: int = 0
    infra_failures: int = 0
    escalation: EscalationRecord | None = None
    pending_action: Any = None
    tickets_created: list[str] = field(default_factory=list)
    _seen: dict[str, dict[str, Any]] = field(default_factory=dict)

    # ---- entrypoint --------------------------------------------------------------------
    async def run(self, tool_use: dict[str, Any]) -> dict[str, Any]:
        name, call_id, raw_args = tool_use["name"], tool_use["id"], tool_use.get("input") or {}
        spec = TOOLS_BY_NAME.get(name)
        if spec is None:
            return self._result(call_id, name, {"error": {"code": "UNKNOWN_TOOL", "message": f"No tool named {name}."}},
                                True)
        if self.calls >= self.settings.agent_max_tool_calls:
            await self.recorder.step(E.StepType.GUARDRAIL, "tool_budget_exhausted", E.StepStatus.BLOCKED,
                                     summary=f"{name} skipped: per-message tool call limit reached")
            return self._result(call_id, name, {"error": {"code": "TOOL_BUDGET_EXHAUSTED", "message":
                                                          "Tool limit reached; answer with what you have or escalate."}},
                                True)
        try:
            args = spec.args_model.model_validate(raw_args)
        except ValidationError as exc:
            self.calls += 1
            errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()][:5]
            step = await self.recorder.step(E.StepType.TOOL_CALL, name, E.StepStatus.ERROR,
                                            summary="invalid tool input", data={"errors": errors})
            await self.recorder.tool(step_id=step, tool_name=name, tool_call_id=call_id, method=None, route=None,
                                     args=raw_args if isinstance(raw_args, dict) else {}, status=None,
                                     outcome=E.ToolOutcome.INVALID_INPUT, error_code="INVALID_INPUT", attempts=0,
                                     latency_ms=0, response_bytes=0, response_summary={})
            return self._result(call_id, name, {"error": {"code": "INVALID_INPUT", "message": "Invalid tool input.",
                                                          "details": errors}}, True)

        dumped = args.model_dump()
        # Loop guard: an identical read repeated in the same run returns the earlier result.
        key = f"{name}:{json.dumps(dumped, sort_keys=True, default=str)}"
        if spec.kind in ("read", "retrieval") and key in self._seen:
            await self.recorder.step(E.StepType.GUARDRAIL, "duplicate_tool_call", E.StepStatus.SKIPPED,
                                     summary=f"{name}: identical call already made in this run; result reused")
            prior = self._seen[key]
            try:
                earlier: Any = json.loads(prior["content"])
            except ValueError:  # truncated result
                earlier = prior["content"]
            note = {"note": "Duplicate call: you already made this exact call in this run. The earlier result is "
                            "repeated; do not call it again.", "result": earlier}
            return self._result(call_id, name, note, prior["is_error"])

        self.calls += 1
        if spec.kind == "proposal":
            return await self._run_proposal(spec, args, call_id)
        result = await self._run_plan(spec, dumped, call_id)
        if spec.kind in ("read", "retrieval"):
            self._seen[key] = result
        return result

    # ---- proposals ----------------------------------------------------------------------
    async def _run_proposal(self, spec: ToolSpec, args: Any, call_id: str) -> dict[str, Any]:
        start = time.perf_counter()
        outcome = await self.actions.propose(spec.action_type, args)
        if outcome.action is not None:
            self.pending_action = outcome.action
        payload = outcome.for_model
        if isinstance(payload.get("eligibility"), dict):
            self.recorder.cite(*payload["eligibility"].get("policy_ids", []))
        await self.recorder.step(
            E.StepType.DECISION, spec.name, E.StepStatus.SUCCESS if outcome.action else E.StepStatus.SKIPPED,
            summary="pending action created; awaiting customer confirmation" if outcome.action
            else f"no action: {(payload.get('eligibility') or {}).get('verdict') or (payload.get('error') or {}).get('code')}",
            data={"order_number": args.order_number}, duration_ms=int((time.perf_counter() - start) * 1000))
        self.recorder.tools_used.append(ToolUseRecord(spec.name, "success" if outcome.action else "not_eligible",
                                                      int((time.perf_counter() - start) * 1000)))
        return self._result(call_id, spec.name, payload, bool(payload.get("error")))

    # ---- HTTP tools (one or more Tool API calls) ------------------------------------------
    def _idempotency_key(self, call: HttpCall) -> str | None:
        if call.body is None:
            return None
        digest = hashlib.sha256(json.dumps(call.body, sort_keys=True).encode()).hexdigest()[:24]
        return f"run-{self.run_id}-{digest}"

    async def _http(self, call: HttpCall) -> ToolHttpResult:
        path = dict(call.path_params)
        if "{me}" in call.path:
            path["me"] = self.customer_ref
        return await self.client.request(call.method, call.path, path_params=path, query=call.query,
                                         json_body=call.body, token=self.read_token, run_id=str(self.run_id),
                                         idempotency_key=self._idempotency_key(call))

    async def _run_plan(self, spec: ToolSpec, args: dict[str, Any], call_id: str | None) -> dict[str, Any]:
        assert spec.plan is not None
        plan = spec.plan(args)
        start = time.perf_counter()
        results = await asyncio.gather(*(self._http(c) for c in plan))
        ok = [r.ok for r in results]
        infra = [r for r in results if r.outcome in _INFRA]
        self.infra_failures += len(infra)
        for r in results:
            if r.ok:
                self._harvest(spec, r.data)

        step_type = (E.StepType.KB_RETRIEVAL if spec.kind == "retrieval" else
                     E.StepType.ESCALATION if spec.name == "escalate_to_human" else E.StepType.TOOL_CALL)
        step_data: dict[str, Any] = {"args": args, "calls": [f"{r.method} {r.route} -> {r.status or r.outcome.value}"
                                                              for r in results]}
        if spec.name == "search_policies" and results[0].ok and isinstance(results[0].data, dict):
            d = results[0].data
            step_data["mode"] = d.get("mode")
            step_data["hits"] = [{"policy_id": h["policy_id"], "section": h["section"], "score": h["score"]}
                                 for h in d.get("results", [])]
        step = await self.recorder.step(step_type, spec.name, E.StepStatus.SUCCESS if all(ok) else E.StepStatus.ERROR,
                                        summary="; ".join(step_data["calls"])[:1000], data=step_data,
                                        duration_ms=int((time.perf_counter() - start) * 1000))
        for r in results:
            await self.recorder.tool(step_id=step, tool_name=spec.name, tool_call_id=call_id, method=r.method,
                                     route=r.route, args=args, status=r.status, outcome=r.outcome,
                                     error_code=(r.error or {}).get("code"), attempts=r.attempts,
                                     latency_ms=r.latency_ms, response_bytes=r.response_bytes,
                                     response_summary=summarize_response(r.data if r.ok else {"error": r.error}))

        if len(plan) == 1 and plan[0].section == "":
            r = results[0]
            if not r.ok:
                payload: dict[str, Any] = {"error": r.error, "http_status": r.status}
                if r.outcome in _INFRA:
                    payload["instructions"] = _INFRA_HINT
                return self._result(call_id, spec.name, payload, True)
            data = spec.compact(r.data) if spec.compact else r.data
            return self._result(call_id, spec.name, data, False)

        # Fan-out: return the sections that succeeded plus an error per failed section.
        combined: dict[str, Any] = {}
        errors: dict[str, Any] = {}
        for c, r in zip(plan, results, strict=True):
            if r.ok:
                combined[c.section] = r.data
            else:
                errors[c.section] = {"error": r.error, "http_status": r.status}
        if not combined:
            payload = {"errors": errors}
            if infra:
                payload["instructions"] = _INFRA_HINT
            return self._result(call_id, spec.name, payload, True)
        if errors:
            combined["errors"] = errors
            if infra:
                combined["instructions"] = "Some sections are unavailable. Don't guess them; say so or escalate (GUARD-001)."
        data = spec.compact(combined) if spec.compact else combined
        return self._result(call_id, spec.name, data, False)

    def _harvest(self, spec: ToolSpec, data: Any) -> None:
        if not isinstance(data, dict):
            return
        self.recorder.cite(*data.get("policy_ids", []))
        if spec.name == "search_policies":
            for hit in data.get("results", [])[:3]:
                self.recorder.cite(hit["policy_id"])
                self.recorder.kb_titles.setdefault(hit["policy_id"], hit["title"])
            if data.get("policy_id") and data.get("title"):
                self.recorder.cite(data["policy_id"])
                self.recorder.kb_titles.setdefault(data["policy_id"], data["title"])
        if spec.name == "check_eligibility" and isinstance(data.get("delay_credit"), dict):
            self.recorder.cite(*data["delay_credit"].get("policy_ids", []))
        if spec.name in ("create_ticket", "escalate_to_human") and data.get("ticket_number"):
            self.tickets_created.append(data["ticket_number"])
            if data.get("escalated"):
                self.escalation = EscalationRecord(data["ticket_number"], data.get("escalation_reason") or "escalated")
            if data.get("policy_id_cited"):
                self.recorder.cite(data["policy_id_cited"])

    async def escalate(self, *, reason: str, summary: str, category: str, policy_id: str | None,
                       priority: str = "high") -> EscalationRecord | None:
        """Deterministic escalation used by finalize when a mandatory handoff was skipped."""
        args = {"reason": reason, "summary": summary, "category": category, "order_number": None,
                "priority": priority, "policy_id": policy_id}
        await self._run_plan(TOOLS_BY_NAME["escalate_to_human"], args, None)
        return self.escalation

    @staticmethod
    def _result(call_id: str | None, name: str, payload: Any, is_error: bool) -> dict[str, Any]:
        text = json.dumps(payload, default=str, separators=(",", ":"))
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + '..."[truncated]"'
        return {"tool_call_id": call_id, "name": name, "content": text, "is_error": is_error}
