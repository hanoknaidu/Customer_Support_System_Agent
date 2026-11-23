"""Executes the LLM's tool calls: validate -> authorize/budget -> dispatch -> trace -> tool_result."""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.agent.actions import ActionManager
from app.agent.recorder import RunRecorder, ToolUseRecord, summarize_response
from app.agent.tools.client import ToolApiClient
from app.agent.tools.registry import TOOLS_BY_NAME, ToolSpec
from app.core.config import Settings
from app.domain import enums as E

MAX_RESULT_CHARS = 14_000
_PATH_PARAM = re.compile(r"{(\w+)}")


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

    # ---- entrypoint --------------------------------------------------------------------
    async def run(self, tool_use: dict[str, Any]) -> dict[str, Any]:
        name, call_id, raw_args = tool_use["name"], tool_use["id"], tool_use.get("input") or {}
        spec = TOOLS_BY_NAME.get(name)
        if spec is None:
            return self._result(call_id, {"error": {"code": "UNKNOWN_TOOL", "message": f"No tool named {name}."}}, True)
        if self.calls >= self.settings.agent_max_tool_calls:
            await self.recorder.step(E.StepType.GUARDRAIL, "tool_budget_exhausted", E.StepStatus.BLOCKED,
                                     summary=f"{name} skipped: per-run tool call limit reached")
            return self._result(call_id, {"error": {"code": "TOOL_BUDGET_EXHAUSTED",
                                                    "message": "Tool limit reached; answer with what you have or escalate."}},
                                True)
        self.calls += 1
        try:
            args = spec.args_model.model_validate(raw_args)
        except ValidationError as exc:
            errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()][:5]
            step = await self.recorder.step(E.StepType.TOOL_CALL, name, E.StepStatus.ERROR,
                                            summary="invalid tool input", data={"errors": errors})
            await self.recorder.tool(step_id=step, tool_name=name, tool_call_id=call_id, method=spec.method,
                                     route=spec.path or None, args=raw_args if isinstance(raw_args, dict) else {},
                                     status=None, outcome=E.ToolOutcome.INVALID_INPUT, error_code="INVALID_INPUT",
                                     attempts=0, latency_ms=0, response_bytes=0, response_summary={})
            return self._result(call_id, {"error": {"code": "INVALID_INPUT", "message": "Invalid tool input.",
                                                    "details": errors}}, True)

        if spec.kind == "proposal":
            return await self._run_proposal(spec, args, call_id)
        return await self._run_http(spec, args.model_dump(), call_id)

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
        return self._result(call_id, payload, bool(payload.get("error")))

    # ---- HTTP tools -----------------------------------------------------------------------
    def _request_parts(self, spec: ToolSpec, args: dict[str, Any]) -> tuple[dict, dict, dict | None, str | None]:
        path_names = set(_PATH_PARAM.findall(spec.path))
        path = {k: v for k, v in args.items() if k in path_names}
        if "me" in path_names:
            path["me"] = self.customer_ref
        query = {spec.query[k]: v for k, v in args.items() if k in spec.query and v is not None}
        if spec.name == "list_customer_orders":
            query["page_size"] = 10
        if spec.name == "search_knowledge_base":
            query["limit"] = self.settings.kb_default_top_k
        body, idem = None, None
        if spec.name == "create_support_ticket":
            body = {"category": args["category"], "subject": args["subject"], "description": args["description"],
                    "order_number": args.get("order_number"), "policy_id": args.get("policy_id")}
            if args.get("claim_type"):
                body["claim"] = {"type": args["claim_type"], "order_item_id": args.get("order_item_id")}
        elif spec.name == "escalate_to_human":
            body = {"category": args["category"], "subject": f"Escalation: {args['reason'][:150]}",
                    "description": args["summary"], "order_number": args.get("order_number"),
                    "priority": args.get("priority") or "high", "escalate": True,
                    "escalation_reason": args["reason"], "policy_id": args.get("policy_id")}
        if body is not None:
            digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:24]
            idem = f"run-{self.run_id}-{digest}"
        return path, query, body, idem

    async def _run_http(self, spec: ToolSpec, args: dict[str, Any], call_id: str | None) -> dict[str, Any]:
        path, query, body, idem = self._request_parts(spec, args)
        res = await self.client.request(spec.method, spec.path, path_params=path, query=query, json_body=body,
                                        token=self.read_token, run_id=str(self.run_id), idempotency_key=idem)
        if res.outcome in (E.ToolOutcome.SERVER_ERROR, E.ToolOutcome.TIMEOUT, E.ToolOutcome.CIRCUIT_OPEN):
            self.infra_failures += 1
        data = res.data
        if res.ok:
            self._harvest(spec, data)
        step_type = E.StepType.KB_RETRIEVAL if spec.name in ("search_knowledge_base", "get_policy_article") \
            else E.StepType.ESCALATION if spec.name == "escalate_to_human" else E.StepType.TOOL_CALL
        step_data: dict[str, Any] = {"args": args}
        if spec.name == "search_knowledge_base" and res.ok:
            step_data["hits"] = [{"policy_id": h["policy_id"], "section": h["section"], "score": h["score"]}
                                 for h in data.get("results", [])]
        step = await self.recorder.step(step_type, spec.name, E.StepStatus.SUCCESS if res.ok else E.StepStatus.ERROR,
                                        summary=f"{res.method} {res.route} -> {res.status or res.outcome.value}",
                                        data=step_data, duration_ms=res.latency_ms)
        await self.recorder.tool(step_id=step, tool_name=spec.name, tool_call_id=call_id, method=res.method,
                                 route=res.route, args=args, status=res.status, outcome=res.outcome,
                                 error_code=(res.error or {}).get("code"), attempts=res.attempts,
                                 latency_ms=res.latency_ms, response_bytes=res.response_bytes,
                                 response_summary=summarize_response(data if res.ok else {"error": res.error}))
        if not res.ok:
            payload = {"error": res.error, "http_status": res.status}
            if res.outcome in (E.ToolOutcome.SERVER_ERROR, E.ToolOutcome.TIMEOUT, E.ToolOutcome.CIRCUIT_OPEN):
                payload["instructions"] = "The system is unavailable. Apologize, don't guess, and escalate (GUARD-001)."
            return self._result(call_id, payload, True)
        if spec.compact is not None:
            data = spec.compact(data)
        return self._result(call_id, data, False)

    def _harvest(self, spec: ToolSpec, data: Any) -> None:
        if not isinstance(data, dict):
            return
        self.recorder.cite(*data.get("policy_ids", []))
        if spec.name == "search_knowledge_base":
            for hit in data.get("results", [])[:3]:
                self.recorder.kb_titles.setdefault(hit["policy_id"], hit["title"])
        if spec.name == "get_policy_article":
            self.recorder.kb_titles.setdefault(data["policy_id"], data["title"])
        if spec.name in ("create_support_ticket", "escalate_to_human") and data.get("ticket_number"):
            self.tickets_created.append(data["ticket_number"])
            if data.get("escalated"):
                self.escalation = EscalationRecord(data["ticket_number"], data.get("escalation_reason") or "escalated")
            if data.get("policy_id_cited"):
                self.recorder.cite(data["policy_id_cited"])

    async def escalate(self, *, reason: str, summary: str, category: str, policy_id: str | None,
                       priority: str = "high") -> EscalationRecord | None:
        """Deterministic escalation used by the finalize step when a mandatory handoff was skipped."""
        args = {"reason": reason, "summary": summary, "category": category, "order_number": None,
                "priority": priority, "policy_id": policy_id}
        await self._run_http(TOOLS_BY_NAME["escalate_to_human"], args, None)
        return self.escalation

    @staticmethod
    def _result(call_id: str | None, payload: Any, is_error: bool) -> dict[str, Any]:
        text = json.dumps(payload, default=str, separators=(",", ":"))
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + '..."[truncated]"'
        block: dict[str, Any] = {"type": "tool_result", "tool_use_id": call_id, "content": text}
        if is_error:
            block["is_error"] = True
        return block

