"""Customer & order read services, plus the facts builder that feeds the policy engine."""

from __future__ import annotations

from datetime import datetime

from app.core.errors import NotFoundError
from app.domain import enums as E
from app.domain import policies as P
from app.models import Customer, Order, PaymentMethod, Refund, Return
from app.repositories.commerce import CustomerRepository, OrderRepository
from app.repositories.support import TicketRepository
from app.schemas import commerce as S
from app.schemas.common import Money, Page, customer_ref
from app.schemas.transactions import RefundOut, ReturnItemOut, ReturnOut, TicketOut
from app.services.platform import AuditService, ServiceContext

STATUS_TEXT: dict[str, tuple[str, str]] = {  # ORD-005
    "pending": ("payment is being authorized", "It clears in minutes and moves to Processing."),
    "processing": ("the order was received and is being prepared",
                   "It ships within 1-2 business days (SHIP-002)."),
    "shipped": ("it has been handed to the carrier", "Track it; it should arrive within the estimate (SHIP-004)."),
    "out_for_delivery": ("it is on the delivery vehicle today", "It usually arrives the same day."),
    "delivered": ("the carrier marked it delivered", "If it wasn't received, follow the delivered-not-received steps (SHIP-007)."),
    "exception": ("the carrier reported a problem", "We follow the delay / lost-package flow (DELAY-001, SHIP-006)."),
    "returned": ("it was returned", "A refund or exchange follows per the return (RET-004)."),
    "cancelled": ("the order was cancelled", "It is refunded per ORD-001."),
}


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


def payment_method_display(pm: PaymentMethod | None) -> str | None:
    if pm is None:
        return None
    if pm.type == E.PaymentMethodType.CARD and pm.brand and pm.last4:
        return f"{pm.brand.value.title()} ending {pm.last4}"
    return pm.type.value.replace("_", " ").title()


def expected_posting(pm: PaymentMethod | None, method: E.RefundMethod) -> str:
    """REF-004 posting windows after a refund is issued."""
    if method in (E.RefundMethod.STORE_CREDIT, E.RefundMethod.GIFT_CARD) or (
            pm is not None and pm.type in (E.PaymentMethodType.STORE_CREDIT, E.PaymentMethodType.GIFT_CARD)):
        return "2-3 hours (store credit / gift card balance)"
    if pm is not None and pm.type == E.PaymentMethodType.CARD:
        return "3-5 business days for credit cards, up to 10 business days for debit cards"
    return "3-5 business days, depending on the payment provider"


def present_refund(r: Refund, order_number: str, rma: str | None = None, pm: PaymentMethod | None = None) -> RefundOut:
    approved = r.approved_by_type.value if r.approved_by_type else None
    return RefundOut(
        refund_id=r.refund_id, order_number=order_number, rma_number=rma, amount=Money.of(r.amount_cents),
        method=r.method.value, status=r.status.value, includes_shipping=r.includes_shipping, approved_by=approved,
        policy_id=r.policy_id, reason=r.reason, issued_at=r.issued_at, created_at=r.created_at,
        expected_posting=expected_posting(pm, r.method) if r.status in (E.RefundStatus.ISSUED, E.RefundStatus.PENDING) else None,
    )


def present_return(r: Return, order_number: str, titles: dict[int, tuple[str, str]] | None = None) -> ReturnOut:
    titles = titles or {}
    return ReturnOut(
        rma_number=r.rma_number, order_number=order_number, reason=r.reason.value, fault=r.fault.value,
        status=r.status.value, resolution=r.resolution.value if r.resolution else None,
        return_shipping_payer=r.return_shipping_payer.value, restocking_fee=Money.of(r.restocking_fee_cents),
        requested_at=r.requested_at, received_at=r.received_at, completed_at=r.completed_at,
        items=[ReturnItemOut(order_item_id=i.order_item_id, sku=titles.get(i.order_item_id, (None, None))[0],
                             title=titles.get(i.order_item_id, (None, None))[1], quantity=i.quantity,
                             condition=i.condition.value if i.condition else None, reason=i.reason)
               for i in r.items],
    )


def present_ticket(t, order_number: str | None, claim_number: str | None = None,
                   expected: str | None = None, with_messages: bool = False) -> TicketOut:
    return TicketOut(
        ticket_number=t.ticket_number, order_number=order_number, channel=t.channel.value,
        category=t.category.value if t.category else None, subject=t.subject, status=t.status.value,
        priority=t.priority.value, escalated=t.escalated, escalation_reason=t.escalation_reason,
        assigned_to=t.assigned_to.value, policy_id_cited=t.policy_id_cited, contact_count=t.contact_count,
        created_at=t.created_at, updated_at=t.updated_at, claim_number=claim_number, expected_response=expected,
        messages=[{"sender": m.sender.value, "body": m.body, "created_at": m.created_at} for m in t.messages]
        if with_messages else [],
    )


class OrderAccess:
    """Loads orders/customers and enforces ownership. A non-owned resource is a 404 (no enumeration)."""

    def __init__(self, ctx: ServiceContext) -> None:
        self.ctx = ctx
        self.orders = OrderRepository(ctx.session)
        self.customers = CustomerRepository(ctx.session)

    def check_customer(self, customer_id: int) -> None:
        if not self.ctx.principal.can_access_customer(customer_id):
            raise NotFoundError("Customer not found.", code="CUSTOMER_NOT_FOUND")

    async def customer(self, customer_id: int) -> Customer:
        self.check_customer(customer_id)
        c = await self.customers.get(customer_id)
        if c is None:
            raise NotFoundError("Customer not found.", code="CUSTOMER_NOT_FOUND")
        return c

    async def order(self, order_number: str, *, full: bool = True, for_update: bool = False) -> Order:
        if for_update:
            locked = await self.orders.get_by_number(order_number, for_update=True)
            if locked is None or not self.ctx.principal.can_access_customer(locked.customer_id):
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
        order = await (self.orders.get_full(order_number) if full else self.orders.get_by_number(order_number))
        if order is None or not self.ctx.principal.can_access_customer(order.customer_id):
            raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
        return order

    async def facts(self, order: Order) -> P.OrderFacts:
        """Assemble the policy-engine view of an order (requires a ``get_full`` order)."""
        customer = await self.customers.get(order.customer_id)
        refunds = await self.orders.refunds(order.order_id)
        returns = await self.orders.returns(order.order_id)
        returned_qty = await self.orders.returned_quantities(order.order_id)
        refunded_return_ids = {r.return_id for r in refunds if r.return_id}
        delivered = [s.delivered_at for s in order.shipments if s.delivered_at]
        captured = sum(p.amount_cents for p in order.payments
                       if p.txn_type == E.TxnType.CAPTURE and p.status == E.PaymentStatus.SETTLED)
        refunded = sum(p.amount_cents for p in order.payments
                       if p.txn_type == E.TxnType.REFUND and p.status in (E.PaymentStatus.SETTLED, E.PaymentStatus.PENDING))
        auth_pending = any(p.txn_type == E.TxnType.AUTHORIZATION and p.status == E.PaymentStatus.PENDING
                           for p in order.payments)
        lines = tuple(
            P.LineFacts(
                order_item_id=i.order_item_id, sku=i.sku, title=i.title, quantity=i.quantity,
                line_total_cents=i.line_total_cents, return_policy_class=i.product.category.return_policy_class,
                is_returnable=i.product.is_returnable, is_final_sale=i.product.is_final_sale,
                is_perishable=i.product.is_perishable, is_hazmat=i.product.is_hazmat,
                hygiene_restricted=i.product.hygiene_restricted, requires_data_wipe=i.product.requires_data_wipe,
                is_bulky=i.product.is_bulky, restocking_fee_pct=i.product.restocking_fee_pct,
                warranty_months=i.product.warranty_months, returned_quantity=returned_qty.get(i.order_item_id, 0),
            )
            for i in order.items
        )
        return P.OrderFacts(
            order_number=order.order_number, status=order.status, placed_at=order.placed_at,
            order_value_cents=order.order_value_cents, subtotal_cents=order.subtotal_cents,
            shipping_cents=order.shipping_cents, tax_cents=order.tax_cents,
            promised_delivery_date=order.promised_delivery_date,
            delivered_at=max(delivered) if delivered else None,
            any_shipment_lost=any(s.status == E.ShipmentStatus.LOST for s in order.shipments),
            any_shipment_shipped=any(s.shipped_at is not None or s.status != E.ShipmentStatus.LABEL_CREATED
                                     for s in order.shipments),
            all_shipments_delivered=bool(order.shipments) and all(s.delivered_at for s in order.shipments),
            captured_cents=max(0, captured - refunded), authorized_only=auth_pending and captured == 0,
            has_prior_refund=bool(refunds), has_open_dispute=await self.orders.has_open_dispute(order.order_id),
            has_pending_refund_approval=await self.orders.pending_refund_approval(order.order_id) is not None,
            delay_credit_already_given=await self.orders.has_delay_credit(order.order_id),
            customer_status=customer.status if customer else E.CustomerStatus.ACTIVE, lines=lines,
            received_return_ids=tuple(r.return_id for r in returns
                                      if r.status in E.RECEIVED_RETURN_STATUSES and r.return_id not in refunded_return_ids
                                      and r.resolution in (None, E.ReturnResolution.REFUND)),
        )


class CustomerService:
    def __init__(self, ctx: ServiceContext) -> None:
        self.ctx = ctx
        self.access = OrderAccess(ctx)

    async def profile(self, customer_id: int) -> S.CustomerOut:
        c = await self.access.customer(customer_id)
        return S.CustomerOut(customer_id=customer_ref(c.customer_id), first_name=c.first_name,
                             last_name=c.last_name, email_masked=mask_email(c.email),
                             loyalty_tier=c.loyalty_tier.value, account_status=c.status.value,
                             member_since=c.created_at)

    async def account(self, customer_id: int) -> S.AccountSummaryOut:
        c = await self.access.customer(customer_id)
        repo = self.access.customers
        methods = await repo.payment_methods(c.customer_id)
        AuditService(self.ctx).record("customer.account.read", "customer", customer_ref(c.customer_id),
                                      customer_id=c.customer_id)
        return S.AccountSummaryOut(
            customer_id=customer_ref(c.customer_id), loyalty_tier=c.loyalty_tier.value,
            account_status=c.status.value, marketing_opt_in=c.marketing_opt_in,
            store_credit_balance=Money.of(await repo.store_credit_balance(c.customer_id)),
            payment_methods=[S.PaymentMethodOut(type=m.type.value, brand=m.brand.value if m.brand else None,
                                                last4=m.last4, is_default=m.is_default,
                                                display=payment_method_display(m) or m.type.value)
                             for m in methods],
            total_orders=await repo.order_count(c.customer_id),
            open_tickets=await repo.open_ticket_count(c.customer_id),
        )

    async def addresses(self, customer_id: int) -> list[S.AddressOut]:
        c = await self.access.customer(customer_id)
        AuditService(self.ctx).record("customer.addresses.read", "customer", customer_ref(c.customer_id),
                                      customer_id=c.customer_id)
        return [S.AddressOut.model_validate(a) for a in await self.access.customers.addresses(c.customer_id)]

    async def orders(self, customer_id: int, *, status: E.OrderStatus | None, placed_from: datetime | None,
                     placed_to: datetime | None, sort: str | None, page: int, page_size: int) -> Page[S.OrderSummaryOut]:
        c = await self.access.customer(customer_id)
        rows, total = await self.access.orders.list_for_customer(
            c.customer_id, status=status, placed_from=placed_from, placed_to=placed_to, sort=sort,
            page=page, page_size=page_size)
        items = [S.OrderSummaryOut(order_number=o.order_number, status=o.status.value, placed_at=o.placed_at,
                                   item_count=int(count), order_value=Money.of(o.order_value_cents),
                                   grand_total=Money.of(o.grand_total_cents),
                                   promised_delivery_date=o.promised_delivery_date, delivered_at=delivered)
                 for o, count, delivered in rows]
        return Page(items=items, page=page, page_size=page_size, total=total, has_next=page * page_size < total)

    async def tickets(self, customer_id: int, *, status: E.TicketStatus | None, sort: str | None, page: int,
                      page_size: int) -> Page[TicketOut]:
        c = await self.access.customer(customer_id)
        rows, total = await TicketRepository(self.ctx.session).list_for_customer(
            c.customer_id, status=status, sort=sort, page=page, page_size=page_size)
        return Page(items=[present_ticket(t, num) for t, num in rows], page=page, page_size=page_size,
                    total=total, has_next=page * page_size < total)


class OrderService:
    def __init__(self, ctx: ServiceContext) -> None:
        self.ctx = ctx
        self.access = OrderAccess(ctx)

    # ---- presenters -----------------------------------------------------------------------
    @staticmethod
    def _items(order: Order) -> list[S.OrderItemOut]:
        return [S.OrderItemOut(order_item_id=i.order_item_id, sku=i.sku, title=i.title, quantity=i.quantity,
                               unit_price=Money.of(i.unit_price_cents), discount=Money.of(i.discount_cents),
                               line_total=Money.of(i.line_total_cents), category=i.product.category.slug,
                               return_policy_class=i.product.category.return_policy_class.value)
                for i in order.items]

    async def details(self, order_number: str) -> S.OrderDetailOut:
        o = await self.access.order(order_number)
        refunds = await self.access.orders.refunds(o.order_id)
        addr = o.shipping_address
        return S.OrderDetailOut(
            order_number=o.order_number, customer_id=customer_ref(o.customer_id), status=o.status.value,
            placed_at=o.placed_at, channel=o.channel.value, shipping_method=o.shipping_method.value,
            promised_delivery_date=o.promised_delivery_date, is_gift=o.is_gift, subtotal=Money.of(o.subtotal_cents),
            discount=Money.of(o.discount_cents), shipping=Money.of(o.shipping_cents), tax=Money.of(o.tax_cents),
            grand_total=Money.of(o.grand_total_cents), order_value=Money.of(o.order_value_cents),
            cancelled_at=o.cancelled_at, cancel_reason=o.cancel_reason,
            shipping_city=addr.city if addr else None, shipping_state=addr.state if addr else None,
            items=self._items(o),
            shipments=[S.ShipmentSummaryOut(carrier=s.carrier.value if s.carrier else None,
                                            tracking_number=s.tracking_number, status=s.status.value,
                                            shipped_at=s.shipped_at, estimated_delivery_date=s.estimated_delivery_date,
                                            delivered_at=s.delivered_at) for s in o.shipments],
            refund_count=len(refunds), open_dispute=await self.access.orders.has_open_dispute(o.order_id),
        )

    async def status(self, order_number: str) -> S.OrderStatusOut:
        o = await self.access.order(order_number)
        meaning, step = STATUS_TEXT.get(o.status.value, ("status unknown", "Escalate if unclear (ORD-005)."))
        if o.status == E.OrderStatus.SHIPPED and any(s.delivered_at for s in o.shipments):
            step = "Part of the order was delivered; the rest is still in transit (split shipment, DMG-003)."
        return S.OrderStatusOut(order_number=o.order_number, status=o.status.value,
                                status_description=f"Order {o.order_number} is '{o.status.value}': {meaning}.",
                                next_step=step, last_updated=o.updated_at,
                                shipment_statuses=[s.status.value for s in o.shipments])

    async def items(self, order_number: str) -> list[S.OrderItemOut]:
        return self._items(await self.access.order(order_number))

    async def tracking(self, order_number: str) -> S.TrackingOut:
        o = await self.access.order(order_number)
        facts = await self.access.facts(o)
        late = P.days_late(facts, self.ctx.now)
        titles = {i.order_item_id: i.title for i in o.items}
        shipments, guidance, policies = [], [], {"SHIP-004"}
        for s in o.shipments:
            url = s.tracking_url
            if s.carrier_ref and s.tracking_number:
                url = s.carrier_ref.tracking_url.replace("{tracking}", s.tracking_number)
            shipments.append(S.ShipmentTrackingOut(
                carrier=s.carrier.value if s.carrier else None, tracking_number=s.tracking_number,
                tracking_url=url, status=s.status.value, shipped_at=s.shipped_at,
                estimated_delivery_date=s.estimated_delivery_date, delivered_at=s.delivered_at,
                delivery_photo_on_file=s.delivery_photo, signed_for=bool(s.signed_by),
                items=[titles.get(si.order_item_id, "item") for si in s.items],
                events=[S.TrackingEventOut(time=e.event_time, status=e.status, location=e.location,
                                           description=e.description) for e in reversed(s.events)]))
            if s.status == E.ShipmentStatus.LABEL_CREATED:
                guidance.append("A new label can take 24-48 hours to show its first carrier scan (SHIP-004).")
            elif s.status == E.ShipmentStatus.LOST:
                guidance.append("The carrier reports this package lost: start a trace, then reship or refund (SHIP-006).")
                policies.add("SHIP-006")
            elif s.status == E.ShipmentStatus.EXCEPTION:
                guidance.append("The carrier reported a delivery exception; follow the delay flow (DELAY-004).")
                policies.add("DELAY-004")
            elif s.status == E.ShipmentStatus.DELIVERED:
                guidance.append("Delivered. If it wasn't received: check around the property and with neighbors, "
                                "then allow 24-48 hours before a reship/refund (SHIP-007).")
                policies.add("SHIP-007")
        split = len(o.shipments) > 1
        if split and any(s.delivered_at for s in o.shipments) and not all(s.delivered_at for s in o.shipments):
            guidance.insert(0, "Items ship in separate parcels: part is delivered, the rest is still in transit (DMG-003).")
            policies.add("DMG-003")
        if late and late >= 3:
            guidance.append(f"The order is {late} days past the promised date and may qualify for a goodwill credit (DELAY-001).")
            policies.add("DELAY-001")
        return S.TrackingOut(order_number=o.order_number, order_status=o.status.value,
                             promised_delivery_date=o.promised_delivery_date, days_late=late, split_shipment=split,
                             shipments=shipments, guidance=list(dict.fromkeys(guidance)), policy_ids=sorted(policies))

    async def delivery_estimate(self, order_number: str) -> S.DeliveryEstimateOut:
        o = await self.access.order(order_number)
        facts = await self.access.facts(o)
        estimates = [s.estimated_delivery_date for s in o.shipments if s.estimated_delivery_date]
        return S.DeliveryEstimateOut(
            order_number=o.order_number, shipping_method=o.shipping_method.value,
            promised_delivery_date=o.promised_delivery_date,
            latest_carrier_estimate=max(estimates) if estimates else None, delivered_at=facts.delivered_at,
            is_delivered=facts.all_shipments_delivered, days_late=P.days_late(facts, self.ctx.now),
            delay_credit=self._delay(P.evaluate_delay_credit(facts, self.ctx.now, self.ctx.policy)),
            policy_ids=["SHIP-003", "DELAY-002"])

    async def payment(self, order_number: str) -> S.PaymentOut:
        o = await self.access.order(order_number)
        captured = sum(p.amount_cents for p in o.payments
                       if p.txn_type == E.TxnType.CAPTURE and p.status == E.PaymentStatus.SETTLED)
        refunded = sum(p.amount_cents for p in o.payments if p.txn_type == E.TxnType.REFUND
                       and p.status in (E.PaymentStatus.SETTLED, E.PaymentStatus.PENDING))
        method = next((p.method for p in o.payments if p.method is not None), None)
        policies = {"PAY-001"}
        if any(p.status == E.PaymentStatus.FAILED for p in o.payments):
            policies.add("PAY-002")
        auth_pending = any(p.txn_type == E.TxnType.AUTHORIZATION and p.status == E.PaymentStatus.PENDING
                           for p in o.payments)
        if auth_pending:
            policies.add("PAY-003")
        dispute = await self.access.orders.has_open_dispute(o.order_id)
        if dispute:
            policies.add("PAY-004")
        AuditService(self.ctx).record("order.payment.read", "order", o.order_number, customer_id=o.customer_id)
        return S.PaymentOut(
            order_number=o.order_number, payment_method=payment_method_display(method),
            captured=Money.of(captured), refunded=Money.of(refunded), net_paid=Money.of(captured - refunded),
            authorization_pending=auth_pending, open_dispute=dispute, policy_ids=sorted(policies),
            events=[S.PaymentEventOut(type=p.txn_type.value, status=p.status.value, amount=Money.of(p.amount_cents),
                                      created_at=p.created_at, failure_reason=p.failure_reason,
                                      method_display=payment_method_display(p.method)) for p in o.payments])

    async def history(self, order_number: str) -> list[S.HistoryEntryOut]:
        o = await self.access.order(order_number)
        recorded = [S.HistoryEntryOut(status=h.status, note=h.note, changed_at=h.changed_at, source="recorded")
                    for h in o.status_history]
        if recorded:
            return recorded
        derived = [S.HistoryEntryOut(status="placed", note="order placed", changed_at=o.placed_at, source="derived")]
        shipped = [s.shipped_at for s in o.shipments if s.shipped_at]
        if shipped:
            derived.append(S.HistoryEntryOut(status="shipped", note="handed to carrier", changed_at=min(shipped),
                                             source="derived"))
        for s in o.shipments:
            if s.status in (E.ShipmentStatus.LOST, E.ShipmentStatus.EXCEPTION) and s.events:
                derived.append(S.HistoryEntryOut(status=s.status.value, note=s.events[-1].description,
                                                 changed_at=s.events[-1].event_time, source="derived"))
        delivered = [s.delivered_at for s in o.shipments if s.delivered_at]
        if delivered:
            derived.append(S.HistoryEntryOut(status="delivered", note="carrier confirmed", changed_at=max(delivered),
                                             source="derived"))
        if o.cancelled_at:
            derived.append(S.HistoryEntryOut(status="cancelled", note=o.cancel_reason, changed_at=o.cancelled_at,
                                             source="derived"))
        return sorted(derived, key=lambda h: h.changed_at)

    async def invoice(self, order_number: str) -> S.InvoiceOut:
        o = await self.access.order(order_number)
        customer = await self.access.customers.get(o.customer_id)
        bill = o.shipping_address
        captured = sum(p.amount_cents for p in o.payments
                       if p.txn_type == E.TxnType.CAPTURE and p.status == E.PaymentStatus.SETTLED)
        refunded = sum(p.amount_cents for p in o.payments if p.txn_type == E.TxnType.REFUND
                       and p.status in (E.PaymentStatus.SETTLED, E.PaymentStatus.PENDING))
        AuditService(self.ctx).record("order.invoice.read", "order", o.order_number, customer_id=o.customer_id)
        return S.InvoiceOut(
            invoice_number=f"INV-{o.order_number.removeprefix('ORD-')}", order_number=o.order_number,
            issued_at=o.placed_at,
            bill_to_name=f"{customer.first_name} {customer.last_name}" if customer else "",
            bill_to_city=bill.city if bill else None, bill_to_state=bill.state if bill else None,
            lines=[S.InvoiceLineOut(sku=i.sku, description=i.title, quantity=i.quantity,
                                    unit_price=Money.of(i.unit_price_cents), discount=Money.of(i.discount_cents),
                                    amount=Money.of(i.line_total_cents)) for i in o.items],
            subtotal=Money.of(o.subtotal_cents), discount=Money.of(o.discount_cents),
            shipping=Money.of(o.shipping_cents), tax=Money.of(o.tax_cents), total=Money.of(o.grand_total_cents),
            payments_received=Money.of(captured), refunds_issued=Money.of(refunded),
            balance_due=Money.of(max(0, o.grand_total_cents - captured)) if captured else Money.of(0))

    async def refunds(self, order_number: str) -> list[RefundOut]:
        o = await self.access.order(order_number)
        returns = {r.return_id: r.rma_number for r in await self.access.orders.returns(o.order_id)}
        pm = next((p.method for p in o.payments if p.method is not None), None)
        return [present_refund(r, o.order_number, returns.get(r.return_id), pm)
                for r in await self.access.orders.refunds(o.order_id)]

    async def returns(self, order_number: str) -> list[ReturnOut]:
        o = await self.access.order(order_number)
        titles = {i.order_item_id: (i.sku, i.title) for i in o.items}
        return [present_return(r, o.order_number, titles) for r in await self.access.orders.returns(o.order_id)]

    # ---- eligibility (read-only; never mutates) --------------------------------------------
    async def refund_eligibility(self, order_number: str, reason: E.ReturnReason) -> S.RefundEligibilityOut:
        o = await self.access.order(order_number)
        d = P.evaluate_refund(await self.access.facts(o), self.ctx.now, self.ctx.policy, reason)
        b = d.estimated_refund
        evidence = any(c.photos_provided for c in await self.access.orders.claims(o.order_id))
        return S.RefundEligibilityOut(
            order_number=o.order_number, reason=reason.value, order_value=Money.of(d.order_value_cents),
            days_since_delivery=d.days_since_delivery, window_ends_on=d.window_ends_on,
            holiday_extension_applied=d.holiday_extension_applied, requires_return=d.requires_return,
            evidence_required=d.evidence_required, evidence_on_file=evidence,
            estimated_refund=None if b is None else S.RefundBreakdownOut(
                items=Money.of(b.items_cents), tax=Money.of(b.tax_cents), shipping=Money.of(b.shipping_cents),
                restocking_fee=Money.of(b.restocking_fee_cents), total=Money.of(b.total_cents), method=b.method.value,
                notes=b.notes),
            **self._decision(d))

    async def return_eligibility(self, order_number: str, reason: E.ReturnReason) -> S.ReturnEligibilityOut:
        o = await self.access.order(order_number)
        d = P.evaluate_return(await self.access.facts(o), self.ctx.now, self.ctx.policy, reason)
        return S.ReturnEligibilityOut(
            order_number=o.order_number, reason=reason.value, days_since_delivery=d.days_since_delivery,
            window_ends_on=d.window_ends_on, holiday_extension_applied=d.holiday_extension_applied,
            return_shipping_payer=d.return_shipping_payer.value, refund_available=d.refund_available,
            items=[S.LineReturnEligibilityOut(**ln.__dict__) for ln in d.lines], **self._decision(d))

    async def cancellation_eligibility(self, order_number: str) -> S.CancellationEligibilityOut:
        o = await self.access.order(order_number)
        d = P.evaluate_cancellation(await self.access.facts(o), self.ctx.now, self.ctx.policy)
        return S.CancellationEligibilityOut(order_number=o.order_number, order_status=o.status.value,
                                            payment_action=d.payment_action, refund=Money.of(d.refund_cents),
                                            **self._decision(d))

    async def delay_credit_eligibility(self, order_number: str) -> S.DelayCreditEligibilityOut:
        o = await self.access.order(order_number)
        return self._delay(P.evaluate_delay_credit(await self.access.facts(o), self.ctx.now, self.ctx.policy))

    @staticmethod
    def _decision(d: P.Decision) -> dict:
        return dict(eligible=d.eligible, verdict=d.verdict, policy_ids=list(dict.fromkeys(d.policy_ids)),
                    reasons=d.reasons, next_steps=d.next_steps, agent_can_approve=d.agent_can_approve,
                    requires_human_approval=d.requires_human_approval, escalate=d.escalate)

    def _delay(self, d: P.DelayCreditDecision) -> S.DelayCreditEligibilityOut:
        return S.DelayCreditEligibilityOut(days_late=d.days_late, credit=Money.of(d.credit_cents),
                                           already_given=d.already_given, **self._decision(d))
