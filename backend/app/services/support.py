"""Support tickets (with claims + escalation + repeat-contact rule) and the staff approval queue."""

from __future__ import annotations

from app.core.errors import BusinessRuleError, ForbiddenError, NotFoundError
from app.domain import enums as E
from app.models import Claim, Order, SupportTicket
from app.repositories.commerce import OrderRepository, StaffRepository
from app.repositories.support import ApprovalRepository, TicketRepository
from app.schemas.common import Money, Page
from app.schemas.transactions import (
    ApprovalDecisionIn,
    ApprovalDecisionOut,
    ApprovalOut,
    TicketCreateIn,
    TicketOut,
)
from app.services.orders import OrderAccess, present_refund, present_ticket
from app.services.platform import AuditService, ServiceContext
from app.services.transactions import _Base

REPEAT_CONTACT_ESCALATION = 3  # ESC-005: third contact on the same unresolved issue


class TicketService:
    def __init__(self, ctx: ServiceContext) -> None:
        self.ctx = ctx
        self.access = OrderAccess(ctx)
        self.repo = TicketRepository(ctx.session)
        self.audit = AuditService(ctx)

    async def create(self, req: TicketCreateIn) -> tuple[int, TicketOut]:
        p = self.ctx.principal
        if p.customer_id is None:
            raise ForbiddenError("Tickets are opened on behalf of a customer.", code="CUSTOMER_CONTEXT_REQUIRED")
        order: Order | None = None
        if req.order_number:
            order = await self.access.order(req.order_number, full=False)

        category = E.TicketCategory(req.category)
        sla = self.ctx.settings.support_sla
        # ESC-005: a repeat contact on the same unresolved order issue bumps the existing ticket.
        existing = (await self.repo.open_ticket_for_order(p.customer_id, order.order_id, category)
                    if order is not None and req.claim is None else None)
        if existing is not None:
            existing.contact_count += 1
            self.repo.add_message(existing.ticket_id, E.MessageSender.CUSTOMER, req.description)
            if (existing.contact_count >= REPEAT_CONTACT_ESCALATION or req.escalate) and not existing.escalated:
                existing.escalated, existing.status, existing.assigned_to = True, E.TicketStatus.ESCALATED, E.AssignedTo.HUMAN
                existing.escalation_reason = req.escalation_reason or (
                    f"Contact #{existing.contact_count} on the same unresolved issue (ESC-005)")
                existing.priority = E.TicketPriority.HIGH
                existing.policy_id_cited = existing.policy_id_cited or "ESC-005"
            await self.ctx.session.flush()
            self.audit.record("ticket.update", "ticket", existing.ticket_number, customer_id=p.customer_id,
                              details={"contact_count": existing.contact_count, "escalated": existing.escalated})
            refreshed = await self.repo.get_by_number(existing.ticket_number)
            return 200, present_ticket(refreshed, req.order_number,
                                       expected=f"A teammate follows up within {sla}." if existing.escalated else None,
                                       with_messages=True)

        escalate = req.escalate or req.priority == E.TicketPriority.URGENT
        priority = E.TicketPriority(req.priority)
        if escalate and priority in (E.TicketPriority.LOW, E.TicketPriority.NORMAL):
            priority = E.TicketPriority.HIGH
        ticket = SupportTicket(
            ticket_number=await self.repo.next_ticket_number(), customer_id=p.customer_id,
            order_id=order.order_id if order else None, channel=E.TicketChannel.CHAT, category=category,
            subject=req.subject, status=E.TicketStatus.ESCALATED if escalate else E.TicketStatus.OPEN,
            priority=priority,
            escalated=escalate, escalation_reason=req.escalation_reason if escalate else None,
            assigned_to=E.AssignedTo.HUMAN if escalate else E.AssignedTo.BOT, policy_id_cited=req.policy_id,
            sentiment=E.Sentiment(req.sentiment) if req.sentiment else None)
        self.repo.add(ticket)
        await self.ctx.session.flush()
        self.repo.add_message(ticket.ticket_id, E.MessageSender.CUSTOMER, req.description)

        claim_number = None
        if req.claim is not None:
            if order is None:
                raise BusinessRuleError("A claim must reference an order.", code="CLAIM_ORDER_REQUIRED")
            if req.claim.order_item_id is not None:
                full = await self.access.order(order.order_number)
                if req.claim.order_item_id not in {i.order_item_id for i in full.items}:
                    raise BusinessRuleError("That item is not part of this order.", code="CLAIM_ITEM_NOT_IN_ORDER")
            claim = Claim(claim_number=await OrderRepository(self.ctx.session).next_claim_number(self.ctx.now),
                          order_id=order.order_id, order_item_id=req.claim.order_item_id, customer_id=p.customer_id,
                          type=E.ClaimType(req.claim.type), status=E.ClaimStatus.AWAITING_PHOTOS,
                          reported_at=self.ctx.now)
            self.ctx.session.add(claim)
            claim_number = claim.claim_number
            self.repo.add_message(ticket.ticket_id, E.MessageSender.BOT,
                                  f"Claim {claim_number} opened; photos of the item, damage and packaging requested (DMG-005).")
        await self.ctx.session.flush()
        self.audit.record("ticket.create", "ticket", ticket.ticket_number, customer_id=p.customer_id,
                          details={"category": category.value, "escalated": escalate, "claim": claim_number,
                                   "order_number": req.order_number})
        expected = (f"A teammate picks this up within {sla} (CON-002)." if escalate
                    else "We'll reply by email within 1 business day (CON-002).")
        created = await self.repo.get_by_number(ticket.ticket_number)
        return 201, present_ticket(created, req.order_number, claim_number, expected, with_messages=True)

    async def get(self, ticket_number: str) -> TicketOut:
        t = await self.repo.get_by_number(ticket_number)
        if t is None or t.customer_id is None or not self.ctx.principal.can_access_customer(t.customer_id):
            raise NotFoundError("Ticket not found.", code="TICKET_NOT_FOUND")
        order_number = None
        if t.order_id:
            o = await self.ctx.session.get(Order, t.order_id)
            order_number = o.order_number if o else None
        return present_ticket(t, order_number, with_messages=True)


class ApprovalService(_Base):
    def _present(self, a, ticket_number: str, order_number: str | None) -> ApprovalOut:
        return ApprovalOut(approval_id=a.approval_id, ticket_number=ticket_number, order_number=order_number,
                           approval_type=a.approval_type.value if a.approval_type else None, reason=a.reason,
                           amount=Money.of(a.amount_cents), status=a.status.value, requested_at=a.requested_at,
                           decided_at=a.decided_at, decided_by=a.decided_by, notes=a.notes)

    async def list(self, status: E.ApprovalStatus | None, page: int, page_size: int) -> Page[ApprovalOut]:
        rows, total = await ApprovalRepository(self.ctx.session).list(status=status, page=page, page_size=page_size)
        return Page(items=[self._present(a, t, o) for a, t, o in rows], page=page, page_size=page_size,
                    total=total, has_next=page * page_size < total)

    async def decide(self, approval_id: int, req: ApprovalDecisionIn) -> ApprovalDecisionOut:
        p = self.ctx.principal
        staff = await StaffRepository(self.ctx.session).get(p.staff_id) if p.staff_id else None
        if staff is None or not staff.is_active:
            raise ForbiddenError("Only active staff can decide approvals.", code="STAFF_REQUIRED")
        approval = await ApprovalRepository(self.ctx.session).get(approval_id, for_update=True)
        if approval is None:
            raise NotFoundError("Approval not found.", code="APPROVAL_NOT_FOUND")
        if approval.status != E.ApprovalStatus.PENDING:
            raise BusinessRuleError(f"Approval is already {approval.status.value}.", code="APPROVAL_NOT_PENDING")
        if req.decision == "approve" and (approval.amount_cents or 0) > staff.approval_limit_cents:
            raise ForbiddenError(f"Amount exceeds your approval limit ({Money.of(staff.approval_limit_cents).display}).",
                                 code="APPROVAL_LIMIT_EXCEEDED")

        order = await self.ctx.session.get(Order, approval.order_id or approval.ticket.order_id) \
            if (approval.order_id or approval.ticket.order_id) else None
        refund_out, message = None, ""
        approval.status = E.ApprovalStatus.APPROVED if req.decision == "approve" else E.ApprovalStatus.REJECTED
        approval.decided_by, approval.decided_at, approval.notes = staff.staff_id, self.ctx.now, req.notes
        ticket = approval.ticket

        payload = approval.payload or {}
        executable = approval.approval_type in (E.ApprovalType.REFUND, E.ApprovalType.CANCELLATION_REFUND) \
            and payload.get("amount_cents") is not None and order is not None
        if req.decision == "approve" and executable:
            full = await self.access.orders.get_full(order.order_number)
            refund = await self._issue_refund(
                full, amount_cents=int(payload["amount_cents"]), reason=str(payload.get("reason")),
                policy_id=str(payload.get("policy_id") or "REF-002"),
                includes_shipping=bool(payload.get("includes_shipping")), return_id=payload.get("return_id"),
                approved_by=E.ApprovedByType.STAFF, staff_id=staff.staff_id)
            pm = next((pay.method for pay in full.payments if pay.method is not None), None)
            refund_out = present_refund(refund, full.order_number, pm=pm)
            ticket.status = E.TicketStatus.RESOLVED
            message = f"Approved; refund {refund_out.amount.display} issued."
        elif req.decision == "approve":
            ticket.status = E.TicketStatus.PENDING
            message = "Approved; this legacy approval has no executable payload, so complete the remedy manually."
        else:
            ticket.status = E.TicketStatus.PENDING
            message = "Rejected; follow up with the customer on the ticket."
        self.ticket_message(ticket.ticket_id, f"Approval {approval.status.value} by staff #{staff.staff_id}.")
        await self.ctx.session.flush()
        self.audit.record(f"approval.{req.decision}", "approval", str(approval.approval_id),
                          customer_id=order.customer_id if order else ticket.customer_id,
                          details={"amount_cents": approval.amount_cents, "type": approval.approval_type})
        return ApprovalDecisionOut(
            approval=self._present(approval, ticket.ticket_number, order.order_number if order else None),
            refund=refund_out, message=message)

    def ticket_message(self, ticket_id: int, body: str) -> None:
        self.tickets.add_message(ticket_id, E.MessageSender.AGENT, body)
