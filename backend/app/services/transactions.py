"""Transactional services: refunds, returns, cancellations, delay credits.

Every write:
  1. locks the order row (``SELECT ... FOR UPDATE``) so concurrent requests serialize,
  2. re-evaluates policy server-side — callers (including the agent) are never trusted,
  3. writes business rows + audit entry in one transaction (idempotency row joins it in the router),
  4. routes anything over the $100 agent limit to the human approval queue instead of executing.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy.exc import IntegrityError

from app.core.errors import BusinessRuleError, ConflictError
from app.domain import enums as E
from app.domain import policies as P
from app.models import Approval, Order, Payment, Refund, Return, ReturnItem, StoreCredit, SupportTicket
from app.repositories.commerce import CustomerRepository, OrderRepository
from app.repositories.support import TicketRepository
from app.schemas.common import Money
from app.schemas.transactions import (
    CancellationRequestIn,
    CancellationResultOut,
    RefundRequestIn,
    RefundRequestResultOut,
    ReturnCreatedOut,
    ReturnRequestIn,
    StoreCreditOut,
)
from app.services.orders import OrderAccess, present_refund, present_return
from app.services.platform import AuditService, ServiceContext


def _rule_error(d: P.Decision, code_prefix: str) -> BusinessRuleError:
    return BusinessRuleError(
        d.reasons[0] if d.reasons else "Not allowed by policy.",
        code=f"{code_prefix}_{d.verdict.upper()}",
        details={"verdict": d.verdict, "policy_ids": d.policy_ids, "next_steps": d.next_steps},
    )


def _approved_by(ctx: ServiceContext) -> E.ApprovedByType:
    if ctx.principal.is_agent:
        return E.ApprovedByType.AI_AGENT
    return E.ApprovedByType.STAFF if ctx.principal.is_staff else E.ApprovedByType.SYSTEM


class _Base:
    def __init__(self, ctx: ServiceContext) -> None:
        self.ctx = ctx
        self.access = OrderAccess(ctx)
        self.orders = OrderRepository(ctx.session)
        self.tickets = TicketRepository(ctx.session)
        self.audit = AuditService(ctx)

    async def _approval_ticket(self, order: Order, *, category: E.TicketCategory, subject: str, reason: str,
                               approval_type: E.ApprovalType, amount_cents: int, payload: dict,
                               policy_id: str) -> tuple[SupportTicket, Approval]:
        """REF-002 / ESC-002: create (or reuse) a human-owned ticket and queue an approval."""
        ticket = SupportTicket(
            ticket_number=await self.tickets.next_ticket_number(), customer_id=order.customer_id,
            order_id=order.order_id, channel=E.TicketChannel.CHAT, category=category, subject=subject,
            status=E.TicketStatus.PENDING_APPROVAL, priority=E.TicketPriority.HIGH, escalated=True,
            escalation_reason=reason, assigned_to=E.AssignedTo.HUMAN, policy_id_cited=policy_id)
        self.tickets.add(ticket)
        await self.ctx.session.flush()
        self.tickets.add_message(ticket.ticket_id, E.MessageSender.BOT,
                                 f"Approval requested: {reason}. Order value ${order.order_value_cents / 100:,.2f}.")
        approval = Approval(ticket_id=ticket.ticket_id, reason=reason, amount_cents=amount_cents,
                            approval_type=approval_type, order_id=order.order_id, payload=payload)
        self.ctx.session.add(approval)
        await self.ctx.session.flush()
        return ticket, approval

    async def _issue_refund(self, order: Order, *, amount_cents: int, reason: str, policy_id: str,
                            includes_shipping: bool, return_id: int | None,
                            approved_by: E.ApprovedByType, staff_id: int | None = None) -> Refund:
        refund = Refund(
            order_id=order.order_id, return_id=return_id, customer_id=order.customer_id, amount_cents=amount_cents,
            method=E.RefundMethod.ORIGINAL_PAYMENT, status=E.RefundStatus.ISSUED, includes_shipping=includes_shipping,
            requires_approval=order.order_value_cents > self.ctx.settings.agent_approval_limit_cents,
            approved_by_type=approved_by, approved_by_staff_id=staff_id, policy_id=policy_id, reason=reason,
            processor_ref=f"re_{uuid.uuid4().hex[:16]}", issued_at=self.ctx.now)
        self.ctx.session.add(refund)
        capture = next((p for p in order.payments if p.txn_type == E.TxnType.CAPTURE), None)
        self.ctx.session.add(Payment(order_id=order.order_id,
                                     payment_method_id=capture.payment_method_id if capture else None,
                                     txn_type=E.TxnType.REFUND, status=E.PaymentStatus.PENDING,
                                     amount_cents=amount_cents, processor_ref=refund.processor_ref))
        try:
            await self.ctx.session.flush()
        except IntegrityError as exc:  # uq_refunds_one_per_order: lost a race with a concurrent refund
            raise ConflictError("This order already has a refund (one refund per order, REF-003).",
                                code="REFUND_ALREADY_EXISTS") from exc
        return refund


class RefundService(_Base):
    async def request(self, order_number: str, req: RefundRequestIn) -> tuple[int, RefundRequestResultOut]:
        reason = E.ReturnReason(req.reason)
        order = await self.access.order(order_number, for_update=True)
        facts = await self.access.facts(order)
        decision = P.evaluate_refund(facts, self.ctx.now, self.ctx.policy, reason)
        if not decision.eligible:
            await self.audit.record_independent("refund.request", "order", order_number,
                                                customer_id=order.customer_id, outcome=E.AuditOutcome.DENIED,
                                                details={"verdict": decision.verdict, "reason": reason.value})
            raise _rule_error(decision, "REFUND")

        store_fault = reason in E.STORE_FAULT_REASONS or decision.verdict.startswith("lost_in_transit")
        lines_by_id = {ln.order_item_id: ln for ln in facts.lines}
        return_id: int | None = None
        policy_id = "REF-001"

        if decision.verdict.startswith("lost_in_transit"):
            policy_id = "SHIP-006"
            breakdown = P.refund_breakdown(facts, [(ln, ln.quantity) for ln in facts.lines], store_fault=True)
        elif store_fault:
            policy_id = "DMG-001"
            if reason is E.ReturnReason.MISSING_ITEM and not facts.all_shipments_delivered:
                raise BusinessRuleError(
                    "Part of this order is still in transit in a separate parcel; it isn't missing yet.",
                    code="SPLIT_SHIPMENT_IN_TRANSIT",
                    details={"policy_ids": ["DMG-003"], "next_steps": ["Share tracking for the remaining parcel."]})
            claims = await self.orders.claims(order.order_id)
            if decision.evidence_required and not any(c.photos_provided for c in claims):
                raise BusinessRuleError(
                    "Photos of the item, the damage and the packaging are required before a store-fault refund.",
                    code="EVIDENCE_REQUIRED",
                    details={"policy_ids": ["DMG-005"],
                             "next_steps": ["Open a claim ticket so the customer can upload photos."]})
            breakdown = decision.estimated_refund
        else:
            all_returns = await self.orders.returns(order.order_id)
            received = [r for r in all_returns if r.return_id in facts.received_return_ids]
            in_flight = [r for r in all_returns if r.status in E.OPEN_RETURN_STATUSES
                         and r.status not in E.RECEIVED_RETURN_STATUSES]
            if not received and in_flight:
                raise BusinessRuleError(
                    f"Return {in_flight[0].rma_number} is in progress; the refund is issued once it is received.",
                    code="RETURN_NOT_YET_RECEIVED",
                    details={"policy_ids": ["RET-004", "REF-004"], "rma_number": in_flight[0].rma_number})
            if not received:
                raise BusinessRuleError(
                    "Change-of-mind refunds are issued once the returned item is received. Start a return first.",
                    code="RETURN_REQUIRED", details={"policy_ids": ["REF-001", "RET-004"],
                                                     "next_steps": ["Create a return (RMA) for the order."]})
            ret = received[0]
            return_id = ret.return_id
            lines = [(lines_by_id[i.order_item_id], i.quantity) for i in ret.items if i.order_item_id in lines_by_id]
            breakdown = P.refund_breakdown(facts, lines, store_fault=ret.fault == E.Fault.STORE,
                                           restocking_fee_cents=ret.restocking_fee_cents)

        assert breakdown is not None
        amount = breakdown.total_cents
        payload = {"reason": reason.value, "return_id": return_id, "policy_id": policy_id,
                   "includes_shipping": store_fault, "amount_cents": amount}

        if decision.requires_human_approval:
            ticket, approval = await self._approval_ticket(
                order, category=E.TicketCategory.REFUNDS, subject=f"Refund approval for {order.order_number}",
                reason=f"Refund {Money.of(amount).display} on order value over $100 (REF-002)",
                approval_type=E.ApprovalType.REFUND, amount_cents=amount, payload=payload, policy_id="REF-002")
            self.audit.record("refund.request", "approval", str(approval.approval_id), customer_id=order.customer_id,
                              details={"order_number": order.order_number, "amount_cents": amount,
                                       "outcome": "pending_human_approval"})
            return 202, RefundRequestResultOut(
                outcome="pending_human_approval", order_number=order.order_number, approval_id=approval.approval_id,
                ticket_number=ticket.ticket_number, amount=Money.of(amount), policy_ids=["REF-002", "ESC-002"],
                message=(f"The refund of {Money.of(amount).display} needs a quick sign-off from a teammate because "
                         f"the order is over $100. Ticket {ticket.ticket_number} has the details; expect an update "
                         f"within {self.ctx.settings.support_sla}."))

        refund = await self._issue_refund(order, amount_cents=amount, reason=reason.value, policy_id=policy_id,
                                          includes_shipping=store_fault, return_id=return_id,
                                          approved_by=_approved_by(self.ctx))
        if return_id is not None:
            ret = next(r for r in await self.orders.returns(order.order_id) if r.return_id == return_id)
            ret.status, ret.completed_at, ret.resolution = E.ReturnStatus.COMPLETED, self.ctx.now, E.ReturnResolution.REFUND
        await self.orders.add_status_history(order.order_id, order.status.value,
                                             f"refund {refund.processor_ref} issued ({policy_id})")
        self.audit.record("refund.create", "refund", str(refund.refund_id), customer_id=order.customer_id,
                          details={"order_number": order.order_number, "amount_cents": amount, "policy_id": policy_id})
        pm = next((p.method for p in order.payments if p.method is not None), None)
        out = present_refund(refund, order.order_number, pm=pm)
        return 201, RefundRequestResultOut(
            outcome="refund_issued", order_number=order.order_number, refund=out, amount=Money.of(amount),
            policy_ids=[policy_id, "REF-004"],
            message=f"Refund of {Money.of(amount).display} issued to the original payment method; "
                    f"it posts in {out.expected_posting}.")


class ReturnService(_Base):
    async def create(self, order_number: str, req: ReturnRequestIn) -> tuple[int, ReturnCreatedOut]:
        order = await self.access.order(order_number, for_update=True)
        facts = await self.access.facts(order)
        reason = E.ReturnReason(req.reason)
        decision = P.evaluate_return(facts, self.ctx.now, self.ctx.policy, reason)
        if not decision.eligible:
            await self.audit.record_independent("return.create", "order", order_number, customer_id=order.customer_id,
                                                outcome=E.AuditOutcome.DENIED, details={"verdict": decision.verdict})
            raise _rule_error(decision, "RETURN")
        if req.resolution == "refund" and not decision.refund_available:
            raise BusinessRuleError("This order was already refunded once; choose an exchange instead.",
                                    code="RETURN_REFUND_NOT_AVAILABLE", details={"policy_ids": ["REF-003"]})

        store_fault = reason in E.STORE_FAULT_REASONS
        line_rules = {ln.order_item_id: ln for ln in decision.lines}
        facts_by_id = {ln.order_item_id: ln for ln in facts.lines}
        requested = req.items or [
            {"order_item_id": ln.order_item_id, "quantity": ln.returnable_quantity, "condition": E.ItemCondition.NEW}
            for ln in decision.lines if ln.returnable]
        items: list[tuple[P.LineFacts, int, E.ItemCondition]] = []
        for it in requested:
            it = it if isinstance(it, dict) else it.model_dump()
            rule = line_rules.get(it["order_item_id"])
            if rule is None:
                raise BusinessRuleError("That item is not part of this order.", code="RETURN_ITEM_NOT_IN_ORDER")
            if not rule.returnable or it["quantity"] > rule.returnable_quantity:
                raise BusinessRuleError(rule.reason or f"Only {rule.returnable_quantity} of '{rule.title}' can be returned.",
                                        code="RETURN_ITEM_NOT_RETURNABLE",
                                        details={"order_item_id": rule.order_item_id, "policy_ids": rule.policy_ids})
            cond = E.ItemCondition(it["condition"])
            line = facts_by_id[rule.order_item_id]
            if not store_fault and cond in (E.ItemCondition.USED, E.ItemCondition.DAMAGED):
                raise BusinessRuleError(f"'{line.title}' must be new/unused for a change-of-mind return.",
                                        code="RETURN_CONDITION_NOT_ACCEPTED", details={"policy_ids": ["RET-003"]})
            if not store_fault and cond is E.ItemCondition.OPENED and line.hygiene_restricted:
                raise BusinessRuleError(f"Opened '{line.title}' can't be returned for hygiene reasons.",
                                        code="RETURN_HYGIENE_OPENED", details={"policy_ids": ["PROD-001", "RET-002"]})
            items.append((line, it["quantity"], cond))
        if not items:
            raise BusinessRuleError("No returnable items were selected.", code="RETURN_NO_ITEMS")

        fee = 0 if store_fault else sum(
            round(ln.line_total_cents * qty / ln.quantity * ln.restocking_fee_pct / 100)
            for ln, qty, cond in items if cond is E.ItemCondition.OPENED and ln.restocking_fee_pct)
        ret = Return(
            rma_number=await self.orders.next_rma_number(self.ctx.now), order_id=order.order_id,
            customer_id=order.customer_id, reason=reason, fault=E.Fault.STORE if store_fault else E.Fault.CUSTOMER,
            status=E.ReturnStatus.LABEL_SENT if store_fault else E.ReturnStatus.REQUESTED,
            resolution=E.ReturnResolution(req.resolution),
            return_shipping_payer=E.ShippingPayer.STORE if store_fault else E.ShippingPayer.CUSTOMER,
            restocking_fee_cents=fee, requested_at=self.ctx.now)
        ret.items = [ReturnItem(order_item_id=ln.order_item_id, quantity=qty, condition=cond, reason=req.note)
                     for ln, qty, cond in items]
        self.ctx.session.add(ret)
        await self.ctx.session.flush()

        estimate = None
        if req.resolution == "refund":
            b = P.refund_breakdown(facts, [(ln, qty) for ln, qty, _ in items], store_fault=store_fault,
                                   restocking_fee_cents=fee)
            estimate = Money.of(b.total_cents)
        s = self.ctx.settings
        instructions = [f"Start or manage the return at {s.returns_portal_url} with your order number and email (RET-004).",
                        "Drop the parcel off within 30 days of starting the return (RET-004)."]
        instructions.append("A prepaid return label is on its way - return shipping is free (RET-005)." if store_fault
                            else "Return shipping is at your cost for a change of mind (RET-005).")
        if any(ln.requires_data_wipe for ln, _, _ in items):
            instructions.append("Factory reset the device and sign out of all accounts before sending it (PROD-003).")
        if fee:
            instructions.append(f"A {Money.of(fee).display} restocking fee applies to opened electronics (RET-009).")
        if req.resolution == "refund":
            instructions.append("Your refund is issued once we receive the item; it then posts per REF-004.")
            if decision.requires_human_approval:
                instructions.append("Because the order is over $100, a teammate approves the refund (REF-002).")
        await self.orders.add_status_history(order.order_id, order.status.value, f"return {ret.rma_number} requested")
        self.audit.record("return.create", "return", ret.rma_number, customer_id=order.customer_id,
                          details={"order_number": order.order_number, "reason": reason.value, "fee_cents": fee})
        titles = {ln.order_item_id: (ln.sku, ln.title) for ln in facts.lines}
        base = present_return(ret, order.order_number, titles)
        return 201, ReturnCreatedOut(**base.model_dump(), estimated_refund=estimate, instructions=instructions,
                                     policy_ids=sorted(set(decision.policy_ids) | {"RET-004"}))


class CancellationService(_Base):
    async def cancel(self, order_number: str, req: CancellationRequestIn) -> tuple[int, CancellationResultOut]:
        order = await self.access.order(order_number, for_update=True)
        facts = await self.access.facts(order)
        decision = P.evaluate_cancellation(facts, self.ctx.now, self.ctx.policy)
        if not decision.eligible:
            await self.audit.record_independent("order.cancel", "order", order_number, customer_id=order.customer_id,
                                                outcome=E.AuditOutcome.DENIED, details={"verdict": decision.verdict})
            raise _rule_error(decision, "CANCEL")

        policies = list(decision.policy_ids)
        if req.delay_related and "DELAY-003" not in policies:
            policies.append("DELAY-003")
        order.status, order.cancelled_at, order.cancel_reason = E.OrderStatus.CANCELLED, self.ctx.now, req.reason
        await self.orders.add_status_history(order.order_id, "cancelled", f"cancelled: {req.reason[:200]}")
        outcome, approval_id, ticket_number = "none", None, None
        refund_cents = decision.refund_cents

        if decision.payment_action == "void_authorization":
            for p in order.payments:
                if p.txn_type == E.TxnType.AUTHORIZATION and p.status == E.PaymentStatus.PENDING:
                    p.status = E.PaymentStatus.VOIDED
                    self.ctx.session.add(Payment(order_id=order.order_id, payment_method_id=p.payment_method_id,
                                                 txn_type=E.TxnType.VOID, status=E.PaymentStatus.SETTLED,
                                                 amount_cents=p.amount_cents, processor_ref=f"void_{uuid.uuid4().hex[:12]}"))
            outcome, refund_cents = "authorization_voided", 0
        elif decision.payment_action == "refund_capture":
            if decision.requires_human_approval:
                ticket, approval = await self._approval_ticket(
                    order, category=E.TicketCategory.ORDER_MANAGEMENT,
                    subject=f"Cancellation refund for {order.order_number}",
                    reason=f"Cancellation refund {Money.of(refund_cents).display} on order over $100 (ORD-001)",
                    approval_type=E.ApprovalType.CANCELLATION_REFUND, amount_cents=refund_cents,
                    payload={"reason": "cancelled_order", "policy_id": "ORD-001", "includes_shipping": True,
                             "amount_cents": refund_cents, "return_id": None}, policy_id="ORD-001")
                outcome, approval_id, ticket_number = "pending_human_approval", approval.approval_id, ticket.ticket_number
            else:
                await self._issue_refund(order, amount_cents=refund_cents, reason="cancelled_order",
                                         policy_id="DELAY-003" if req.delay_related else "ORD-001",
                                         includes_shipping=True, return_id=None, approved_by=_approved_by(self.ctx))
                outcome = "refund_issued"
        await self.ctx.session.flush()
        self.audit.record("order.cancel", "order", order.order_number, customer_id=order.customer_id,
                          details={"payment_action": decision.payment_action, "refund_outcome": outcome,
                                   "refund_cents": refund_cents, "delay_related": req.delay_related})
        message = {
            "authorization_voided": "Order cancelled. The payment was only authorized, so the hold is released and "
                                    "nothing is charged; holds drop off in 3-10 business days depending on the bank (PAY-003).",
            "refund_issued": f"Order cancelled and {Money.of(refund_cents).display} refunded in full to the original "
                             "payment method" + (" within 7 working days (DELAY-003)." if req.delay_related else "."),
            "pending_human_approval": f"Order cancelled. The {Money.of(refund_cents).display} refund goes to the "
                                      f"original payment method after a teammate's sign-off (ticket {ticket_number}).",
            "none": "Order cancelled.",
        }[outcome]
        return 200, CancellationResultOut(
            order_number=order.order_number, status=order.status.value, cancelled_at=self.ctx.now,
            payment_action=decision.payment_action, refund_outcome=outcome, refund_amount=Money.of(refund_cents),
            approval_id=approval_id, ticket_number=ticket_number, policy_ids=policies, message=message)


class CreditService(_Base):
    async def grant_delay_credit(self, order_number: str) -> tuple[int, StoreCreditOut]:
        order = await self.access.order(order_number, for_update=True)
        facts = await self.access.facts(order)
        decision = P.evaluate_delay_credit(facts, self.ctx.now, self.ctx.policy)
        if not decision.eligible:
            raise _rule_error(decision, "DELAY_CREDIT")
        expires = (self.ctx.now + timedelta(days=365)).date()  # PROMO-001: 12 months
        credit = StoreCredit(customer_id=order.customer_id, amount_cents=decision.credit_cents,
                             reason=E.StoreCreditReason.GOODWILL_DELAY, source_order_id=order.order_id,
                             policy_id="DELAY-001", expires_at=expires, created_at=self.ctx.now)
        self.ctx.session.add(credit)
        try:
            await self.ctx.session.flush()
        except IntegrityError as exc:  # uq_store_credits_one_delay_credit_per_order (DELAY-005)
            raise ConflictError("A delay credit was already applied to this order.",
                                code="DELAY_CREDIT_ALREADY_GIVEN") from exc
        balance = await CustomerRepository(self.ctx.session).store_credit_balance(order.customer_id)
        self.audit.record("store_credit.create", "order", order.order_number, customer_id=order.customer_id,
                          details={"amount_cents": decision.credit_cents, "days_late": decision.days_late})
        return 201, StoreCreditOut(order_number=order.order_number, amount=Money.of(decision.credit_cents),
                                   reason=credit.reason.value, policy_id=credit.policy_id,
                                   expires_at=expires.isoformat(), new_balance=Money.of(balance),
                                   created_at=self.ctx.now)
