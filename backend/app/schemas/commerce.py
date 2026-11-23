"""Tool API response/request schemas: customers, orders, fulfillment, payments, products, invoices."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import Field

from app.schemas.common import ApiModel, Money, PolicyDecision

# ------------------------------------------------------------------------------ customers --


class CustomerOut(ApiModel):
    customer_id: str = Field(description="Public customer reference, e.g. CUST1001")
    first_name: str
    last_name: str
    email_masked: str
    loyalty_tier: str
    account_status: str
    member_since: datetime


class AddressOut(ApiModel):
    label: str | None
    recipient_name: str
    line1: str
    line2: str | None
    city: str
    state: str
    postal_code: str
    country: str
    is_default_shipping: bool
    is_default_billing: bool


class PaymentMethodOut(ApiModel):
    type: str
    brand: str | None
    last4: str | None
    is_default: bool
    display: str


class AccountSummaryOut(ApiModel):
    customer_id: str
    loyalty_tier: str
    account_status: str
    marketing_opt_in: bool
    store_credit_balance: Money
    payment_methods: list[PaymentMethodOut]
    total_orders: int
    open_tickets: int


class OrderSummaryOut(ApiModel):
    order_number: str
    status: str
    placed_at: datetime
    item_count: int
    order_value: Money
    grand_total: Money
    promised_delivery_date: date | None
    delivered_at: datetime | None


# ------------------------------------------------------------------------------ orders -----


class OrderItemOut(ApiModel):
    order_item_id: int
    sku: str
    title: str
    quantity: int
    unit_price: Money
    discount: Money
    line_total: Money
    category: str | None = None
    return_policy_class: str | None = None


class ShipmentSummaryOut(ApiModel):
    carrier: str | None
    tracking_number: str | None
    status: str
    shipped_at: datetime | None
    estimated_delivery_date: date | None
    delivered_at: datetime | None


class OrderDetailOut(ApiModel):
    order_number: str
    customer_id: str
    status: str
    placed_at: datetime
    channel: str
    shipping_method: str
    promised_delivery_date: date | None
    is_gift: bool
    subtotal: Money
    discount: Money
    shipping: Money
    tax: Money
    grand_total: Money
    order_value: Money = Field(description="After discounts, excluding shipping and tax (GLOSS-001)")
    cancelled_at: datetime | None
    cancel_reason: str | None
    shipping_city: str | None = None
    shipping_state: str | None = None
    items: list[OrderItemOut]
    shipments: list[ShipmentSummaryOut]
    refund_count: int
    open_dispute: bool


class OrderStatusOut(ApiModel):
    order_number: str
    status: str
    status_description: str
    next_step: str
    last_updated: datetime
    shipment_statuses: list[str]
    policy_ids: list[str] = ["ORD-005"]


class TrackingEventOut(ApiModel):
    time: datetime
    status: str
    location: str | None
    description: str


class ShipmentTrackingOut(ApiModel):
    carrier: str | None
    tracking_number: str | None
    tracking_url: str | None
    status: str
    shipped_at: datetime | None
    estimated_delivery_date: date | None
    delivered_at: datetime | None
    delivery_photo_on_file: bool
    signed_for: bool
    items: list[str]
    events: list[TrackingEventOut]


class TrackingOut(ApiModel):
    order_number: str
    order_status: str
    promised_delivery_date: date | None
    days_late: int | None
    split_shipment: bool
    shipments: list[ShipmentTrackingOut]
    guidance: list[str]
    policy_ids: list[str]


class DeliveryEstimateOut(ApiModel):
    order_number: str
    shipping_method: str
    promised_delivery_date: date | None
    latest_carrier_estimate: date | None
    delivered_at: datetime | None
    is_delivered: bool
    days_late: int | None
    delay_credit: DelayCreditEligibilityOut
    policy_ids: list[str]


class PaymentEventOut(ApiModel):
    type: str
    status: str
    amount: Money
    created_at: datetime
    failure_reason: str | None
    method_display: str | None


class PaymentOut(ApiModel):
    order_number: str
    payment_method: str | None
    captured: Money
    refunded: Money
    net_paid: Money
    authorization_pending: bool
    events: list[PaymentEventOut]
    open_dispute: bool
    policy_ids: list[str]


class HistoryEntryOut(ApiModel):
    status: str
    note: str | None
    changed_at: datetime
    source: str = Field(description="'recorded' (order_status_history) or 'derived' (fulfillment facts)")


class InvoiceLineOut(ApiModel):
    sku: str
    description: str
    quantity: int
    unit_price: Money
    discount: Money
    amount: Money


class InvoiceOut(ApiModel):
    invoice_number: str
    order_number: str
    issued_at: datetime
    bill_to_name: str
    bill_to_city: str | None
    bill_to_state: str | None
    lines: list[InvoiceLineOut]
    subtotal: Money
    discount: Money
    shipping: Money
    tax: Money
    total: Money
    payments_received: Money
    refunds_issued: Money
    balance_due: Money


# ------------------------------------------------------------------------------ eligibility


class RefundBreakdownOut(ApiModel):
    items: Money
    tax: Money
    shipping: Money
    restocking_fee: Money
    total: Money
    method: str
    notes: list[str]


class RefundEligibilityOut(PolicyDecision):
    order_number: str
    reason: str
    order_value: Money
    days_since_delivery: int | None
    window_ends_on: date | None
    holiday_extension_applied: bool
    requires_return: bool = Field(description="Change of mind: item must come back before refund")
    evidence_required: bool = Field(description="Store-fault claims need photos (DMG-005)")
    evidence_on_file: bool = Field(default=False, description="A claim with photos already exists on the order")
    estimated_refund: RefundBreakdownOut | None


class LineReturnEligibilityOut(ApiModel):
    order_item_id: int
    sku: str
    title: str
    returnable: bool
    returnable_quantity: int
    conditions: list[str]
    restocking_fee_pct_if_opened: int
    reason: str | None
    policy_ids: list[str]


class ReturnEligibilityOut(PolicyDecision):
    order_number: str
    reason: str
    days_since_delivery: int | None
    window_ends_on: date | None
    holiday_extension_applied: bool
    return_shipping_payer: str
    refund_available: bool
    items: list[LineReturnEligibilityOut]


class CancellationEligibilityOut(PolicyDecision):
    order_number: str
    order_status: str
    payment_action: str
    refund: Money


class DelayCreditEligibilityOut(PolicyDecision):
    days_late: int | None
    credit: Money
    already_given: bool


DeliveryEstimateOut.model_rebuild()

# ------------------------------------------------------------------------------ products ---


class ProductOut(ApiModel):
    sku: str
    title: str
    description: str | None
    brand: str | None
    category: str
    price: Money
    in_stock: bool
    stock_quantity: int
    restock_eta: date | None
    returnable: bool
    final_sale: bool
    return_policy_class: str
    restocking_fee_pct: int
    warranty_months: int
    warranty_type: str | None
    variants: list[str] = []


class CategoryOut(ApiModel):
    slug: str
    name: str
    return_policy_class: str
    default_returnable: bool
