"""Returns, refunds, claims, disputes, privacy requests, store credit and warranties."""

from __future__ import annotations

from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, created_at, enum_type, flag, money, pk, updated_at
from app.domain import enums as E


class Return(Base):
    __tablename__ = "returns"

    return_id: Mapped[int] = pk()
    rma_number: Mapped[str] = mapped_column(sa.String(32), nullable=False, unique=True)
    order_id: Mapped[int] = mapped_column(sa.ForeignKey("orders.order_id"), nullable=False, index=True)
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.customer_id"), nullable=False, index=True)
    reason: Mapped[E.ReturnReason] = mapped_column(enum_type(E.ReturnReason), nullable=False)
    fault: Mapped[E.Fault] = mapped_column(enum_type(E.Fault), nullable=False)
    status: Mapped[E.ReturnStatus] = mapped_column(
        enum_type(E.ReturnStatus), nullable=False, server_default=E.ReturnStatus.REQUESTED.value)
    resolution: Mapped[E.ReturnResolution | None] = mapped_column(enum_type(E.ReturnResolution))
    return_shipping_payer: Mapped[E.ShippingPayer] = mapped_column(
        enum_type(E.ShippingPayer), nullable=False, server_default=E.ShippingPayer.CUSTOMER.value)
    restocking_fee_cents: Mapped[int] = money()
    requested_at: Mapped[datetime] = created_at()
    received_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    inspected_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()

    items: Mapped[list[ReturnItem]] = relationship(lazy="raise", order_by="ReturnItem.return_item_id")


class ReturnItem(Base):
    __tablename__ = "return_items"
    __table_args__ = (sa.CheckConstraint("quantity > 0", name="quantity_pos"),)

    return_item_id: Mapped[int] = pk()
    return_id: Mapped[int] = mapped_column(
        sa.ForeignKey("returns.return_id", ondelete="CASCADE"), nullable=False, index=True)
    order_item_id: Mapped[int] = mapped_column(sa.ForeignKey("order_items.order_item_id"), nullable=False)
    quantity: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    condition: Mapped[E.ItemCondition | None] = mapped_column(enum_type(E.ItemCondition))
    reason: Mapped[str | None] = mapped_column(sa.Text)


class Refund(Base):
    """One row per refund. ``uq_refunds_one_per_order`` enforces REF-003 at the database level."""

    __tablename__ = "refunds"
    __table_args__ = (
        sa.Index("uq_refunds_one_per_order", "order_id", unique=True),
        sa.CheckConstraint("amount_cents >= 0", name="amount_nonneg"),
    )

    refund_id: Mapped[int] = pk()
    order_id: Mapped[int] = mapped_column(sa.ForeignKey("orders.order_id"), nullable=False)
    return_id: Mapped[int | None] = mapped_column(sa.ForeignKey("returns.return_id"))
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.customer_id"), nullable=False, index=True)
    amount_cents: Mapped[int] = money(default=None)
    method: Mapped[E.RefundMethod] = mapped_column(enum_type(E.RefundMethod), nullable=False)
    status: Mapped[E.RefundStatus] = mapped_column(
        enum_type(E.RefundStatus), nullable=False, server_default=E.RefundStatus.PENDING.value)
    includes_shipping: Mapped[bool] = flag()
    requires_approval: Mapped[bool] = flag()
    approved_by_type: Mapped[E.ApprovedByType | None] = mapped_column(enum_type(E.ApprovedByType))
    approved_by_staff_id: Mapped[int | None] = mapped_column(sa.ForeignKey("support_staff.staff_id"))
    policy_id: Mapped[str | None] = mapped_column(sa.String(20))
    reason: Mapped[str | None] = mapped_column(sa.Text)
    processor_ref: Mapped[str | None] = mapped_column(sa.String(120))
    issued_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at()


class Claim(Base):
    __tablename__ = "claims"

    claim_id: Mapped[int] = pk()
    claim_number: Mapped[str] = mapped_column(sa.String(32), nullable=False, unique=True)
    order_id: Mapped[int] = mapped_column(sa.ForeignKey("orders.order_id"), nullable=False, index=True)
    order_item_id: Mapped[int | None] = mapped_column(sa.ForeignKey("order_items.order_item_id"))
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.customer_id"), nullable=False, index=True)
    type: Mapped[E.ClaimType] = mapped_column(enum_type(E.ClaimType), nullable=False)
    status: Mapped[E.ClaimStatus] = mapped_column(
        enum_type(E.ClaimStatus), nullable=False, server_default=E.ClaimStatus.OPEN.value)
    resolution: Mapped[E.ClaimResolution | None] = mapped_column(enum_type(E.ClaimResolution))
    photos_provided: Mapped[bool] = flag()
    photos_url: Mapped[str | None] = mapped_column(sa.String(500))
    reported_at: Mapped[datetime] = created_at()
    resolved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at()


class PaymentDispute(Base):
    """Chargebacks. While one is open the store must not also refund (PAY-004)."""

    __tablename__ = "payment_disputes"
    __table_args__ = (sa.CheckConstraint("amount_cents >= 0", name="amount_nonneg"),)

    dispute_id: Mapped[int] = pk()
    order_id: Mapped[int] = mapped_column(sa.ForeignKey("orders.order_id"), nullable=False, index=True)
    payment_id: Mapped[int] = mapped_column(sa.ForeignKey("payments.payment_id"), nullable=False)
    reason: Mapped[E.DisputeReason] = mapped_column(enum_type(E.DisputeReason), nullable=False)
    amount_cents: Mapped[int] = money(default=None)
    status: Mapped[E.DisputeStatus] = mapped_column(enum_type(E.DisputeStatus), nullable=False)
    opened_at: Mapped[datetime] = created_at()
    respond_by: Mapped[date | None] = mapped_column(sa.Date)
    created_at: Mapped[datetime] = created_at()


class PrivacyRequest(Base):
    __tablename__ = "privacy_requests"

    request_id: Mapped[int] = pk()
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.customer_id"), nullable=False, index=True)
    request_type: Mapped[E.PrivacyRequestType] = mapped_column(enum_type(E.PrivacyRequestType), nullable=False)
    status: Mapped[E.PrivacyRequestStatus] = mapped_column(
        enum_type(E.PrivacyRequestStatus), nullable=False, server_default=E.PrivacyRequestStatus.RECEIVED.value)
    received_at: Mapped[datetime] = created_at()
    acknowledge_by: Mapped[date] = mapped_column(sa.Date, nullable=False)
    respond_by: Mapped[date] = mapped_column(sa.Date, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at()


class StoreCredit(Base):
    """Ledger: positive = granted, negative = redeemed; balance = SUM(amount_cents)."""

    __tablename__ = "store_credits"
    __table_args__ = (
        # DELAY-005: at most one delay goodwill credit per order, enforced by the database.
        sa.Index("uq_store_credits_one_delay_credit_per_order", "source_order_id", unique=True,
                 postgresql_where=sa.text("reason = 'goodwill_delay'")),
    )

    store_credit_id: Mapped[int] = pk()
    customer_id: Mapped[int] = mapped_column(
        sa.ForeignKey("customers.customer_id", ondelete="CASCADE"), nullable=False, index=True)
    amount_cents: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    reason: Mapped[E.StoreCreditReason] = mapped_column(enum_type(E.StoreCreditReason), nullable=False)
    source_order_id: Mapped[int | None] = mapped_column(sa.ForeignKey("orders.order_id"))
    policy_id: Mapped[str | None] = mapped_column(sa.String(20))
    expires_at: Mapped[date | None] = mapped_column(sa.Date)
    created_at: Mapped[datetime] = created_at()


class Warranty(Base):
    __tablename__ = "warranties"

    warranty_id: Mapped[int] = pk()
    order_item_id: Mapped[int | None] = mapped_column(sa.ForeignKey("order_items.order_item_id"))
    product_id: Mapped[int] = mapped_column(sa.ForeignKey("products.product_id"), nullable=False)
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.customer_id"), nullable=False, index=True)
    type: Mapped[E.WarrantyKind] = mapped_column(enum_type(E.WarrantyKind), nullable=False)
    starts_at: Mapped[date] = mapped_column(sa.Date, nullable=False)
    ends_at: Mapped[date] = mapped_column(sa.Date, nullable=False)
    status: Mapped[E.WarrantyStatus] = mapped_column(
        enum_type(E.WarrantyStatus), nullable=False, server_default=E.WarrantyStatus.ACTIVE.value)
    created_at: Mapped[datetime] = created_at()


class WarrantyClaim(Base):
    __tablename__ = "warranty_claims"

    warranty_claim_id: Mapped[int] = pk()
    warranty_id: Mapped[int] = mapped_column(
        sa.ForeignKey("warranties.warranty_id", ondelete="CASCADE"), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.Text)
    status: Mapped[E.WarrantyClaimStatus] = mapped_column(
        enum_type(E.WarrantyClaimStatus), nullable=False, server_default=E.WarrantyClaimStatus.SUBMITTED.value)
    resolution: Mapped[str | None] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()
