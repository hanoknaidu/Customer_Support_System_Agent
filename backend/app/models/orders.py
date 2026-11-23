"""Orders, fulfillment and payment-event tables."""

from __future__ import annotations

from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, created_at, enum_type, flag, money, pk, updated_at
from app.domain import enums as E


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        sa.Index("ix_orders_customer_placed", "customer_id", "placed_at"),
        *(sa.CheckConstraint(f"{c} >= 0", name=f"{c}_nonneg")
          for c in ("subtotal_cents", "discount_cents", "shipping_cents", "tax_cents", "grand_total_cents")),
    )

    order_id: Mapped[int] = pk()
    order_number: Mapped[str] = mapped_column(sa.String(32), nullable=False, unique=True)
    customer_id: Mapped[int] = mapped_column(sa.ForeignKey("customers.customer_id"), nullable=False, index=True)
    status: Mapped[E.OrderStatus] = mapped_column(
        enum_type(E.OrderStatus), nullable=False, server_default=E.OrderStatus.PENDING.value, index=True)
    placed_at: Mapped[datetime] = created_at()
    promised_delivery_date: Mapped[date | None] = mapped_column(sa.Date)
    shipping_method: Mapped[E.ShippingMethod] = mapped_column(
        enum_type(E.ShippingMethod), nullable=False, server_default=E.ShippingMethod.STANDARD.value)
    shipping_address_id: Mapped[int | None] = mapped_column(sa.ForeignKey("addresses.address_id"))
    billing_address_id: Mapped[int | None] = mapped_column(sa.ForeignKey("addresses.address_id"))
    channel: Mapped[E.OrderChannel] = mapped_column(
        enum_type(E.OrderChannel), nullable=False, server_default=E.OrderChannel.WEB.value)
    currency: Mapped[str] = mapped_column(sa.String(3), nullable=False, server_default="USD")
    subtotal_cents: Mapped[int] = money()
    discount_cents: Mapped[int] = money()
    shipping_cents: Mapped[int] = money()
    tax_cents: Mapped[int] = money()
    grand_total_cents: Mapped[int] = money()
    # Canonical "order value" for the $100 approval threshold (GLOSS-001): after discounts,
    # excluding shipping and tax.
    order_value_cents: Mapped[int] = mapped_column(
        sa.BigInteger, sa.Computed("subtotal_cents - discount_cents", persisted=True))
    is_gift: Mapped[bool] = flag()
    notes: Mapped[str | None] = mapped_column(sa.Text)
    cancelled_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()

    items: Mapped[list[OrderItem]] = relationship(lazy="raise", order_by="OrderItem.order_item_id")
    shipments: Mapped[list[Shipment]] = relationship(lazy="raise", order_by="Shipment.shipment_id")
    payments: Mapped[list[Payment]] = relationship(lazy="raise", order_by="Payment.payment_id")
    status_history: Mapped[list[OrderStatusHistory]] = relationship(
        lazy="raise", order_by="OrderStatusHistory.changed_at")
    shipping_address = relationship("Address", foreign_keys=[shipping_address_id], lazy="raise")


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        sa.CheckConstraint("quantity > 0", name="quantity_pos"),
        sa.CheckConstraint("unit_price_cents >= 0", name="unit_price_nonneg"),
        sa.CheckConstraint("line_total_cents >= 0", name="line_total_nonneg"),
    )

    order_item_id: Mapped[int] = pk()
    order_id: Mapped[int] = mapped_column(
        sa.ForeignKey("orders.order_id", ondelete="CASCADE"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(sa.ForeignKey("products.product_id"), nullable=False, index=True)
    variant_id: Mapped[int | None] = mapped_column(sa.ForeignKey("product_variants.variant_id"))
    sku: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    title: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    unit_price_cents: Mapped[int] = money(default=None)
    quantity: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    discount_cents: Mapped[int] = money()
    tax_cents: Mapped[int] = money()
    line_total_cents: Mapped[int] = money(default=None)
    is_gift: Mapped[bool] = flag()
    created_at: Mapped[datetime] = created_at()

    product = relationship("Product", lazy="raise")


class OrderStatusHistory(Base):
    __tablename__ = "order_status_history"

    history_id: Mapped[int] = pk()
    order_id: Mapped[int] = mapped_column(
        sa.ForeignKey("orders.order_id", ondelete="CASCADE"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    note: Mapped[str | None] = mapped_column(sa.Text)
    changed_at: Mapped[datetime] = created_at()


class OrderPromotion(Base):
    __tablename__ = "order_promotions"

    order_id: Mapped[int] = mapped_column(sa.ForeignKey("orders.order_id", ondelete="CASCADE"), primary_key=True)
    promotion_id: Mapped[int] = mapped_column(sa.ForeignKey("promotions.promotion_id"), primary_key=True)
    amount_applied_cents: Mapped[int] = money(default=None)


class Shipment(Base):
    __tablename__ = "shipments"

    shipment_id: Mapped[int] = pk()
    order_id: Mapped[int] = mapped_column(
        sa.ForeignKey("orders.order_id", ondelete="CASCADE"), nullable=False, index=True)
    carrier: Mapped[E.CarrierName | None] = mapped_column(enum_type(E.CarrierName))
    carrier_id: Mapped[int | None] = mapped_column(sa.ForeignKey("carriers.carrier_id"))
    tracking_number: Mapped[str | None] = mapped_column(sa.String(64), index=True)
    status: Mapped[E.ShipmentStatus] = mapped_column(
        enum_type(E.ShipmentStatus), nullable=False, server_default=E.ShipmentStatus.LABEL_CREATED.value)
    shipped_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    estimated_delivery_date: Mapped[date | None] = mapped_column(sa.Date)
    delivered_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))  # carrier-confirmed
    signed_by: Mapped[str | None] = mapped_column(sa.String(120))
    delivery_photo: Mapped[bool] = flag()
    tracking_url: Mapped[str | None] = mapped_column(sa.String(500))
    shipping_cost_cents: Mapped[int] = money()
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()

    events: Mapped[list[ShipmentEvent]] = relationship(lazy="raise", order_by="ShipmentEvent.event_time")
    items: Mapped[list[ShipmentItem]] = relationship(lazy="raise")
    carrier_ref = relationship("Carrier", lazy="raise")


class ShipmentItem(Base):
    __tablename__ = "shipment_items"
    __table_args__ = (sa.CheckConstraint("quantity > 0", name="quantity_pos"),)

    shipment_item_id: Mapped[int] = pk()
    shipment_id: Mapped[int] = mapped_column(
        sa.ForeignKey("shipments.shipment_id", ondelete="CASCADE"), nullable=False, index=True)
    order_item_id: Mapped[int] = mapped_column(sa.ForeignKey("order_items.order_item_id"), nullable=False)
    quantity: Mapped[int] = mapped_column(sa.Integer, nullable=False)


class ShipmentEvent(Base):
    __tablename__ = "shipment_events"
    __table_args__ = (sa.Index("ix_shipment_events_ship_time", "shipment_id", "event_time"),)

    event_id: Mapped[int] = pk()
    shipment_id: Mapped[int] = mapped_column(
        sa.ForeignKey("shipments.shipment_id", ondelete="CASCADE"), nullable=False)
    event_time: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    location: Mapped[str | None] = mapped_column(sa.String(120))
    description: Mapped[str] = mapped_column(sa.Text, nullable=False)


class Payment(Base):
    """Payment event log: authorization / capture / refund / void."""

    __tablename__ = "payments"
    __table_args__ = (sa.CheckConstraint("amount_cents >= 0", name="amount_nonneg"),)

    payment_id: Mapped[int] = pk()
    order_id: Mapped[int] = mapped_column(
        sa.ForeignKey("orders.order_id", ondelete="CASCADE"), nullable=False, index=True)
    payment_method_id: Mapped[int | None] = mapped_column(sa.ForeignKey("payment_methods.payment_method_id"))
    txn_type: Mapped[E.TxnType] = mapped_column(enum_type(E.TxnType), nullable=False)
    status: Mapped[E.PaymentStatus] = mapped_column(enum_type(E.PaymentStatus), nullable=False)
    amount_cents: Mapped[int] = money(default=None)
    currency: Mapped[str] = mapped_column(sa.String(3), nullable=False, server_default="USD")
    processor_ref: Mapped[str | None] = mapped_column(sa.String(120))
    failure_reason: Mapped[str | None] = mapped_column(sa.String(120))
    created_at: Mapped[datetime] = created_at()

    method = relationship("PaymentMethod", lazy="raise")
