"""Human-in-the-loop gate for transactional actions.

``propose`` (called when the LLM uses a ``propose_*`` tool) runs the read-only eligibility check
through the Tool API and stores a *pending action* with a customer-facing summary. Nothing is
executed. ``execute`` runs only from the confirmation code path — never from the LLM loop — using a
delegated token carrying exactly one write scope and an Idempotency-Key derived from the action id,
so a double-click or a retry can't execute twice.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.security import Scope, TokenService
from app.domain import enums as E
from app.harness.recorder import RunRecorder, summarize_response
from app.harness.tools.client import ToolApiClient, ToolHttpResult
from app.models import AgentPendingAction
from app.repositories.agent import AgentRepository

ACTION_HTTP: dict[E.ActionType, tuple[str, Scope]] = {
    E.ActionType.RETURN: ("/api/v1/orders/{order_number}/returns", Scope.RETURNS_WRITE),
    E.ActionType.REFUND: ("/api/v1/orders/{order_number}/refunds", Scope.REFUNDS_WRITE),
    E.ActionType.CANCELLATION: ("/api/v1/orders/{order_number}/cancellation", Scope.ORDERS_CANCEL),
    E.ActionType.DELAY_CREDIT: ("/api/v1/orders/{order_number}/delay-credits", Scope.CREDITS_WRITE),
}


@dataclass
class ProposalOutcome:
    for_model: dict[str, Any]
    action: AgentPendingAction | None = None


@dataclass
class ExecutionOutcome:
    ok: bool
    reply: str
    result: dict[str, Any]
    infra_failure: bool = False


def _not_eligible(decision: dict[str, Any], extra: str | None = None) -> ProposalOutcome:
    out = {"proposal_created": False, "eligibility": decision,
           "instructions": "Explain the verdict, reasons and next_steps to the customer; cite the policy_ids."}
    if extra:
        out["note"] = extra
    return ProposalOutcome(out)


class ActionManager:
    def __init__(self, *, client: ToolApiClient, tokens: TokenService, session_factory: async_sessionmaker[AsyncSession],
                 settings: Settings, recorder: RunRecorder, run_id: uuid.UUID, session_id: str, customer_id: int,
                 read_token: str, now: datetime) -> None:
        self.client, self.tokens, self.sf, self.s = client, tokens, session_factory, settings
        self.recorder, self.run_id, self.session_id = recorder, run_id, session_id
        self.customer_id, self.read_token, self.now = customer_id, read_token, now

    async def _get(self, route: str, order_number: str, query: dict | None = None) -> ToolHttpResult:
        res = await self.client.request("GET", route, path_params={"order_number": order_number},
                                        token=self.read_token, run_id=str(self.run_id), query=query)
        return res

    async def _record_check(self, name: str, res: ToolHttpResult, args: dict) -> None:
        step = await self.recorder.step(E.StepType.VALIDATION, name,
                                        E.StepStatus.SUCCESS if res.ok else E.StepStatus.ERROR,
                                        summary=f"{res.method} {res.route} -> {res.status}",
                                        data={"verdict": (res.data or {}).get("verdict") if res.ok else None},
                                        duration_ms=res.latency_ms)
        await self.recorder.tool(step_id=step, tool_name=name, tool_call_id=None, method=res.method, route=res.route,
                                 args=args, status=res.status, outcome=res.outcome,
                                 error_code=(res.error or {}).get("code"), attempts=res.attempts,
                                 latency_ms=res.latency_ms, response_bytes=res.response_bytes,
                                 response_summary=summarize_response(res.data if res.ok else {"error": res.error}))

    # ------------------------------------------------------------------------------ propose -
    async def propose(self, action_type: E.ActionType, args: BaseModel) -> ProposalOutcome:
        a = args.model_dump()
        order = a["order_number"]
        if action_type is E.ActionType.REFUND:
            return await self._propose_refund(order, a["reason"])
        if action_type is E.ActionType.RETURN:
            return await self._propose_return(order, a["reason"], a["resolution"], a.get("items"))
        if action_type is E.ActionType.CANCELLATION:
            return await self._propose_cancel(order, a["reason"], bool(a.get("delay_related")))
        return await self._propose_delay_credit(order)

    async def _propose_refund(self, order: str, reason: str) -> ProposalOutcome:
        res = await self._get("/api/v1/orders/{order_number}/refund-eligibility", order, {"reason": reason})
        await self._record_check("check_refund_eligibility", res, {"order_number": order, "reason": reason})
        if not res.ok:
            return ProposalOutcome({"proposal_created": False, "error": res.error})
        d = res.data
        if not d["eligible"]:
            return _not_eligible(d)
        if d.get("requires_return"):
            # Change of mind: the refund is issued on receipt, so the action is a return-for-refund.
            return await self._propose_return(order, reason, "refund", None, refund_decision=d)
        if d.get("evidence_required") and not d.get("evidence_on_file"):
            return _not_eligible(d, "Photos are required before a store-fault refund (DMG-005). Open a claim with "
                                    "create_support_ticket (set claim_type) so the customer can upload them.")
        total = (d.get("estimated_refund") or {}).get("total", {}).get("display", "the eligible amount")
        if d["requires_human_approval"]:
            summary = (f"Submit a refund request of {total} for {order} for a teammate's approval "
                       f"(orders over $100 need sign-off, REF-002). You'll get an update within {self.s.support_sla}.")
        else:
            summary = f"Refund {total} for {order} to your original payment method."
        preview = {"order_number": order, "refund_total": total, "reason": reason,
                   "requires_human_approval": d["requires_human_approval"], "method": "original payment method"}
        return await self._store(E.ActionType.REFUND, order, {"reason": reason}, summary, preview, d["policy_ids"])

    async def _propose_return(self, order: str, reason: str, resolution: str, items: list[dict] | None,
                              refund_decision: dict | None = None) -> ProposalOutcome:
        res = await self._get("/api/v1/orders/{order_number}/return-eligibility", order, {"reason": reason})
        await self._record_check("check_return_eligibility", res, {"order_number": order, "reason": reason})
        if not res.ok:
            return ProposalOutcome({"proposal_created": False, "error": res.error})
        d = res.data
        if not d["eligible"]:
            return _not_eligible(d)
        if resolution == "refund" and not d.get("refund_available", True):
            return _not_eligible(d, "This order was already refunded once (REF-003); offer an exchange instead.")
        lines = {ln["order_item_id"]: ln for ln in d["items"]}
        chosen = items or [{"order_item_id": ln["order_item_id"], "quantity": ln["returnable_quantity"],
                            "condition": "new"} for ln in d["items"] if ln["returnable"]]
        problems: list[str] = []
        for it in chosen:
            line = lines.get(it["order_item_id"])
            if line is None:
                problems.append(f"order_item_id {it['order_item_id']} is not on this order")
            elif not line["returnable"]:
                problems.append(f"{line['title']}: {line['reason'] or 'not returnable'}")
            elif it["quantity"] > line["returnable_quantity"]:
                problems.append(f"{line['title']}: only {line['returnable_quantity']} can be returned")
        if problems or not chosen:
            return _not_eligible(d, "Some items can't be returned: " + "; ".join(problems or ["no returnable items"]))

        titles = [f"{lines[it['order_item_id']]['title']} x{it['quantity']}" for it in chosen]
        payer = "free (prepaid label)" if d["return_shipping_payer"] == "store" else "at your cost"
        parts = [f"Start a return for {order}: {', '.join(titles)}. Return shipping is {payer}."]
        fees = [lines[it["order_item_id"]] for it in chosen
                if lines[it["order_item_id"]]["restocking_fee_pct_if_opened"] and it.get("condition") == "opened"]
        if fees:
            parts.append(f"A {fees[0]['restocking_fee_pct_if_opened']}% restocking fee applies to opened electronics (RET-009).")
        if resolution == "refund":
            est = ((refund_decision or {}).get("estimated_refund") or {}).get("total", {}).get("display")
            amount = f" of about {est}" if est and not fees else ""
            parts.append(f"Once we receive it, the refund{amount} goes to your original payment method.")
            if d.get("requires_human_approval") or (refund_decision or {}).get("requires_human_approval"):
                parts.append("Because the order is over $100, a teammate approves the refund (REF-002).")
        else:
            parts.append(f"Resolution: {resolution.replace('_', ' ')}.")
        preview = {"order_number": order, "items": titles, "resolution": resolution,
                   "return_shipping": d["return_shipping_payer"], "window_ends_on": d.get("window_ends_on")}
        arguments = {"reason": reason, "resolution": resolution, "items": chosen}
        policies = sorted(set(d["policy_ids"]) | set((refund_decision or {}).get("policy_ids", [])))
        return await self._store(E.ActionType.RETURN, order, arguments, " ".join(parts), preview, policies)

    async def _propose_cancel(self, order: str, reason: str, delay_related: bool) -> ProposalOutcome:
        res = await self._get("/api/v1/orders/{order_number}/cancellation-eligibility", order)
        await self._record_check("check_cancellation_eligibility", res, {"order_number": order})
        if not res.ok:
            return ProposalOutcome({"proposal_created": False, "error": res.error})
        d = res.data
        if not d["eligible"]:
            return _not_eligible(d)
        refund = d["refund"]["display"]
        if d["payment_action"] == "void_authorization":
            pay = "Nothing has been charged yet, so the payment hold is simply released."
        elif d["requires_human_approval"]:
            pay = f"The {refund} refund to your original payment method needs a teammate's sign-off (order over $100)."
        else:
            pay = f"{refund} is refunded in full to your original payment method."
        summary = f"Cancel order {order}. {pay}"
        preview = {"order_number": order, "payment_action": d["payment_action"], "refund": refund,
                   "requires_human_approval": d["requires_human_approval"]}
        return await self._store(E.ActionType.CANCELLATION, order, {"reason": reason, "delay_related": delay_related},
                                 summary, preview, d["policy_ids"])

    async def _propose_delay_credit(self, order: str) -> ProposalOutcome:
        res = await self._get("/api/v1/orders/{order_number}/delivery-estimate", order)
        await self._record_check("get_delivery_estimate", res, {"order_number": order})
        if not res.ok:
            return ProposalOutcome({"proposal_created": False, "error": res.error})
        d = res.data["delay_credit"]
        if not d["eligible"]:
            return _not_eligible(d)
        summary = (f"Add a {d['credit']['display']} goodwill store credit to your account for the {d['days_late']}-day "
                   f"delay on {order}. Store credit expires after 12 months and isn't redeemable for cash.")
        return await self._store(E.ActionType.DELAY_CREDIT, order, {}, summary,
                                 {"order_number": order, "credit": d["credit"]["display"], "days_late": d["days_late"]},
                                 d["policy_ids"])

    async def _store(self, action_type: E.ActionType, order: str, arguments: dict, summary: str, preview: dict,
                     policy_ids: list[str]) -> ProposalOutcome:
        action = AgentPendingAction(
            action_id=uuid.uuid4(), session_id=self.session_id, run_id=self.run_id, customer_id=self.customer_id,
            action_type=action_type, order_number=order, arguments=arguments, summary=summary, preview=preview,
            policy_ids=policy_ids, status=E.PendingActionStatus.PENDING,
            expires_at=self.now + timedelta(seconds=self.s.agent_confirmation_ttl_s))
        async with self.sf() as s, s.begin():
            repo = AgentRepository(s)
            await repo.supersede_pending(self.session_id, self.now)
            repo.add_action(action)
        self.recorder.cite(*policy_ids)
        await self.recorder.step(E.StepType.CONFIRMATION, "confirmation_requested", summary=summary,
                                 data={"action_id": str(action.action_id), "action_type": action_type.value,
                                       "order_number": order, "preview": preview})
        return ProposalOutcome({
            "proposal_created": True, "action_id": str(action.action_id), "summary": summary, "preview": preview,
            "policy_ids": policy_ids,
            "instructions": "Nothing has been executed. Present this summary in your own words and ask the "
                            "customer to confirm (they can reply 'yes' or use the confirm button). Do not say it is done.",
        }, action)

    # ------------------------------------------------------------------------------ execute -
    async def execute(self, action: AgentPendingAction) -> ExecutionOutcome:
        route, scope = ACTION_HTTP[action.action_type]
        token = self.tokens.issue_agent_token(self.customer_id, str(self.run_id), frozenset({scope}))
        res = await self.client.request("POST", route, path_params={"order_number": action.order_number},
                                        token=token, run_id=str(self.run_id), json_body=action.arguments,
                                        idempotency_key=f"agent-action-{action.action_id}")
        step = await self.recorder.step(
            E.StepType.TOOL_CALL, f"execute_{action.action_type.value}",
            E.StepStatus.SUCCESS if res.ok else E.StepStatus.ERROR,
            summary=f"POST {route} -> {res.status}", duration_ms=res.latency_ms,
            data={"action_id": str(action.action_id), "outcome": res.outcome.value})
        await self.recorder.tool(step_id=step, tool_name=f"execute_{action.action_type.value}", tool_call_id=None,
                                 method="POST", route=route, args=action.arguments, status=res.status,
                                 outcome=res.outcome, error_code=(res.error or {}).get("code"), attempts=res.attempts,
                                 latency_ms=res.latency_ms, response_bytes=res.response_bytes,
                                 response_summary=summarize_response(res.data if res.ok else {"error": res.error}))
        if res.ok:
            d = res.data or {}
            self.recorder.cite(*d.get("policy_ids", []))
            return ExecutionOutcome(True, self._success_reply(action, d), {"http_status": res.status, "data": d})
        err = res.error or {}
        infra = res.outcome in (E.ToolOutcome.SERVER_ERROR, E.ToolOutcome.TIMEOUT, E.ToolOutcome.CIRCUIT_OPEN)
        if infra:
            reply = "I'm sorry - something went wrong on our side while processing that, and I can't confirm it went through."
        else:
            reply = f"I wasn't able to complete that: {err.get('message', 'it is not allowed by policy')}"
            if steps := (err.get("details") or {}).get("next_steps"):
                reply += " " + " ".join(steps[:2])
        return ExecutionOutcome(False, reply, {"http_status": res.status, "error": err}, infra_failure=infra)

    @staticmethod
    def _success_reply(action: AgentPendingAction, d: dict) -> str:
        if action.action_type is E.ActionType.RETURN:
            steps = " ".join(d.get("instructions", [])[:4])
            return f"Your return {d.get('rma_number')} for {action.order_number} is set up. {steps}".strip()
        if action.action_type is E.ActionType.DELAY_CREDIT:
            return (f"Done - {d['amount']['display']} store credit has been added for the delay on {action.order_number}. "
                    f"Your store-credit balance is now {d['new_balance']['display']} (expires {d.get('expires_at')}).")
        return d.get("message") or "Done."
