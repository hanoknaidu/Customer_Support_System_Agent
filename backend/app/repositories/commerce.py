"""Read/write queries for customers, orders, fulfillment, payments, after-sales and catalog."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import selectinload

from app.domain import enums as E
from app.models import (
    Address,
    Approval,
    Category,
    Claim,
    Customer,
    Order,
    OrderItem,
    OrderStatusHistory,
    Payment,
    PaymentDispute,
    PaymentMethod,
    Product,
    Refund,
    Return,
    ReturnItem,
    Shipment,
    StoreCredit,
    SupportStaff,
    SupportTicket,
)
from app.models.sequences import CLAIM_NUMBER_SEQ, RMA_NUMBER_SEQ
from app.repositories.base import Repository, apply_sort, paginate

PENDING_REFUND_APPROVAL_TYPES = (E.ApprovalType.REFUND, E.ApprovalType.CANCELLATION_REFUND,
                                 E.ApprovalType.DAMAGE_REMEDY)


class CustomerRepository(Repository):
    async def get(self, customer_id: int) -> Customer | None:
        return await self.session.get(Customer, customer_id)

    async def get_by_email(self, email: str) -> Customer | None:
        return await self.session.scalar(sa.select(Customer).where(sa.func.lower(Customer.email) == email.lower()))

    async def addresses(self, customer_id: int) -> Sequence[Address]:
        stmt = (sa.select(Address).where(Address.customer_id == customer_id)
                .order_by(Address.is_default_shipping.desc(), Address.address_id))
        return (await self.session.scalars(stmt)).all()

    async def payment_methods(self, customer_id: int) -> Sequence[PaymentMethod]:
        stmt = (sa.select(PaymentMethod).where(PaymentMethod.customer_id == customer_id)
                .order_by(PaymentMethod.is_default.desc(), PaymentMethod.payment_method_id))
        return (await self.session.scalars(stmt)).all()

    async def store_credit_balance(self, customer_id: int) -> int:
        total = await self.session.scalar(
            sa.select(sa.func.coalesce(sa.func.sum(StoreCredit.amount_cents), 0)).where(
                StoreCredit.customer_id == customer_id))
        return int(total or 0)

    async def order_count(self, customer_id: int) -> int:
        return int(await self.session.scalar(
            sa.select(sa.func.count()).select_from(Order).where(Order.customer_id == customer_id)) or 0)

    async def open_ticket_count(self, customer_id: int) -> int:
        open_states = [E.TicketStatus.OPEN, E.TicketStatus.PENDING, E.TicketStatus.PENDING_APPROVAL,
                       E.TicketStatus.ESCALATED]
        return int(await self.session.scalar(
            sa.select(sa.func.count()).select_from(SupportTicket).where(
                SupportTicket.customer_id == customer_id, SupportTicket.status.in_(open_states))) or 0)

    async def first_order_match(self, order_number: str, email: str) -> Customer | None:
        """ACCT-001 verification: order number + checkout email must both match."""
        stmt = (sa.select(Customer).join(Order, Order.customer_id == Customer.customer_id)
                .where(Order.order_number == order_number, sa.func.lower(Customer.email) == email.lower()))
        return await self.session.scalar(stmt)


class StaffRepository(Repository):
    async def get(self, staff_id: int) -> SupportStaff | None:
        return await self.session.get(SupportStaff, staff_id)

    async def get_by_email(self, email: str) -> SupportStaff | None:
        return await self.session.scalar(
            sa.select(SupportStaff).where(sa.func.lower(SupportStaff.email) == email.lower()))


class OrderRepository(Repository):
    _SORTABLE = {"placed_at": Order.placed_at, "order_value": Order.order_value_cents, "status": Order.status}

    async def get_by_number(self, order_number: str, *, for_update: bool = False) -> Order | None:
        stmt = sa.select(Order).where(Order.order_number == order_number)
        if for_update:
            stmt = stmt.with_for_update()
        return await self.session.scalar(stmt)

    async def get_full(self, order_number: str) -> Order | None:
        stmt = (
            sa.select(Order)
            .where(Order.order_number == order_number)
            .options(
                selectinload(Order.items).selectinload(OrderItem.product).selectinload(Product.category),
                selectinload(Order.shipments).selectinload(Shipment.events),
                selectinload(Order.shipments).selectinload(Shipment.items),
                selectinload(Order.shipments).selectinload(Shipment.carrier_ref),
                selectinload(Order.payments).selectinload(Payment.method),
                selectinload(Order.status_history),
                selectinload(Order.shipping_address),
            )
            .execution_options(populate_existing=True)
        )
        return await self.session.scalar(stmt)

    async def list_for_customer(
        self, customer_id: int, *, status: E.OrderStatus | None, placed_from: datetime | None,
        placed_to: datetime | None, sort: str | None, page: int, page_size: int,
    ) -> tuple[Sequence[sa.Row], int]:
        item_count = (sa.select(sa.func.coalesce(sa.func.sum(OrderItem.quantity), 0))
                      .where(OrderItem.order_id == Order.order_id).scalar_subquery())
        delivered = (sa.select(sa.func.max(Shipment.delivered_at))
                     .where(Shipment.order_id == Order.order_id).scalar_subquery())
        stmt = sa.select(Order, item_count.label("item_count"), delivered.label("delivered_at")).where(
            Order.customer_id == customer_id)
        if status:
            stmt = stmt.where(Order.status == status)
        if placed_from:
            stmt = stmt.where(Order.placed_at >= placed_from)
        if placed_to:
            stmt = stmt.where(Order.placed_at < placed_to)
        stmt = apply_sort(stmt, sort, self._SORTABLE, "-placed_at")
        return await paginate(self.session, stmt, page, page_size)

    # ---- after-sales facts ---------------------------------------------------------------
    async def refunds(self, order_id: int) -> Sequence[Refund]:
        return (await self.session.scalars(
            sa.select(Refund).where(Refund.order_id == order_id).order_by(Refund.created_at))).all()

    async def returns(self, order_id: int) -> Sequence[Return]:
        stmt = (sa.select(Return).where(Return.order_id == order_id)
                .options(selectinload(Return.items)).order_by(Return.requested_at))
        return (await self.session.scalars(stmt)).all()

    async def claims(self, order_id: int) -> Sequence[Claim]:
        return (await self.session.scalars(
            sa.select(Claim).where(Claim.order_id == order_id).order_by(Claim.reported_at))).all()

    async def has_open_dispute(self, order_id: int) -> bool:
        return bool(await self.session.scalar(sa.select(sa.exists().where(
            PaymentDispute.order_id == order_id, PaymentDispute.status.in_(list(E.OPEN_DISPUTE_STATUSES))))))

    async def has_delay_credit(self, order_id: int) -> bool:
        return bool(await self.session.scalar(sa.select(sa.exists().where(
            StoreCredit.source_order_id == order_id, StoreCredit.reason == E.StoreCreditReason.GOODWILL_DELAY,
            StoreCredit.amount_cents > 0))))

    async def pending_refund_approval(self, order_id: int) -> Approval | None:
        stmt = (
            sa.select(Approval)
            .join(SupportTicket, SupportTicket.ticket_id == Approval.ticket_id)
            .where(
                Approval.status == E.ApprovalStatus.PENDING,
                sa.or_(Approval.order_id == order_id, SupportTicket.order_id == order_id),
                sa.or_(Approval.approval_type.is_(None), Approval.approval_type.in_(PENDING_REFUND_APPROVAL_TYPES)),
            )
            .order_by(Approval.requested_at.desc())
            .limit(1)
        )
        return await self.session.scalar(stmt)

    async def returned_quantities(self, order_id: int) -> dict[int, int]:
        excluded = [E.ReturnStatus.REJECTED, E.ReturnStatus.CANCELLED]
        stmt = (sa.select(ReturnItem.order_item_id, sa.func.sum(ReturnItem.quantity))
                .join(Return, Return.return_id == ReturnItem.return_id)
                .where(Return.order_id == order_id, Return.status.not_in(excluded))
                .group_by(ReturnItem.order_item_id))
        return {oid: int(q) for oid, q in (await self.session.execute(stmt)).all()}

    # ---- writes ----------------------------------------------------------------------------
    def add(self, obj: object) -> None:
        self.session.add(obj)

    async def flush(self) -> None:
        await self.session.flush()

    async def add_status_history(self, order_id: int, status: str, note: str) -> None:
        self.session.add(OrderStatusHistory(order_id=order_id, status=status, note=note))

    async def next_rma_number(self, now: datetime) -> str:
        seq = await self.session.scalar(sa.select(RMA_NUMBER_SEQ.next_value()))
        return f"RMA-{now.year}-{int(seq):06d}"

    async def next_claim_number(self, now: datetime) -> str:
        seq = await self.session.scalar(sa.select(CLAIM_NUMBER_SEQ.next_value()))
        return f"CLM-{now.year}-{int(seq):06d}"


class CatalogRepository(Repository):
    _SORTABLE = {"title": Product.title, "price": Product.price_cents, "sku": Product.sku}

    async def search(self, *, q: str | None, category: str | None, in_stock: bool | None, sort: str | None,
                     page: int, page_size: int) -> tuple[Sequence[sa.Row], int]:
        stmt = (sa.select(Product).join(Category, Category.category_id == Product.category_id)
                .options(selectinload(Product.category), selectinload(Product.variants))
                .where(Product.lifecycle_status != E.ProductLifecycle.DISCONTINUED))
        if q:
            like = f"%{q.lower()}%"
            stmt = stmt.where(sa.or_(sa.func.lower(Product.title).like(like),
                                     sa.func.lower(sa.func.coalesce(Product.brand, "")).like(like),
                                     sa.func.lower(Product.sku).like(like)))
        if category:
            stmt = stmt.where(Category.slug == category)
        if in_stock is not None:
            stmt = stmt.where((Product.stock_quantity > 0) if in_stock else (Product.stock_quantity == 0))
        stmt = apply_sort(stmt, sort, self._SORTABLE, "title")
        return await paginate(self.session, stmt, page, page_size)

    async def get_by_sku(self, sku: str) -> Product | None:
        stmt = (sa.select(Product).where(sa.func.upper(Product.sku) == sku.upper())
                .options(selectinload(Product.category), selectinload(Product.variants)))
        return await self.session.scalar(stmt)

    async def categories(self) -> Sequence[Category]:
        return (await self.session.scalars(sa.select(Category).order_by(Category.name))).all()
