"""Schemas for transactional Tool APIs: refunds, returns, cancellations, credits, tickets, approvals."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.domain import enums as E
from app.schemas.common import ApiModel, Money

# ------------------------------------------------------------------------------ refunds ----


class RefundRequestIn(ApiModel):
    reason: E.ReturnReason = Field(description="Why the refund is requested. Store-fault reasons need evidence.")
    note: str | None = Field(default=None, max_length=500)


class RefundOut(ApiModel):
    refund_id: int
    order_number: str
    rma_number: str | None
    amount: Money
    method: str
    status: str
    includes_shipping: bool
    approved_by: str | None
    policy_id: str | None
    reason: str | None
    issued_at: datetime | None
    created_at: datetime
    expected_posting: str | None = None


class RefundRequestResultOut(ApiModel):
    outcome: Literal["refund_issued", "pending_human_approval"]
    order_number: str
    refund: RefundOut | None = None
    approval_id: int | None = None
    ticket_number: str | None = None
    amount: Money
    policy_ids: list[str]
    message: str


# ------------------------------------------------------------------------------ returns ----


class ReturnItemIn(ApiModel):
    order_item_id: int
    quantity: int = Field(ge=1, le=100)
    condition: E.ItemCondition = E.ItemCondition.NEW


class ReturnRequestIn(ApiModel):
    reason: E.ReturnReason
    resolution: Literal["refund", "exchange", "store_credit"] = "refund"
    items: list[ReturnItemIn] | None = Field(
        default=None, description="Lines to return; omit to return every returnable line in full.")
    note: str | None = Field(default=None, max_length=500)


class ReturnItemOut(ApiModel):
    order_item_id: int
    sku: str | None = None
    title: str | None = None
    quantity: int
    condition: str | None
    reason: str | None


class ReturnOut(ApiModel):
    rma_number: str
    order_number: str
    reason: str
    fault: str
    status: str
    resolution: str | None
    return_shipping_payer: str
    restocking_fee: Money
    requested_at: datetime
    received_at: datetime | None
    completed_at: datetime | None
    items: list[ReturnItemOut]


class ReturnCreatedOut(ReturnOut):
    estimated_refund: Money | None
    instructions: list[str]
    policy_ids: list[str]


# ------------------------------------------------------------------------------ cancellation


class CancellationRequestIn(ApiModel):
    reason: str = Field(min_length=3, max_length=300)
    delay_related: bool = Field(default=False, description="Customer cancels because the order is late (DELAY-003)")


class CancellationResultOut(ApiModel):
    order_number: str
    status: str
    cancelled_at: datetime
    payment_action: str
    refund_outcome: Literal["none", "authorization_voided", "refund_issued", "pending_human_approval"]
    refund_amount: Money
    approval_id: int | None
    ticket_number: str | None
    policy_ids: list[str]
    message: str


# ------------------------------------------------------------------------------ credits ----


class DelayCreditRequestIn(ApiModel):
    note: str | None = Field(default=None, max_length=300)


class StoreCreditOut(ApiModel):
    order_number: str
    amount: Money
    reason: str
    policy_id: str | None
    expires_at: str | None
    new_balance: Money
    created_at: datetime


# ------------------------------------------------------------------------------ tickets ----


class ClaimIn(ApiModel):
    type: E.ClaimType
    order_item_id: int | None = None


class TicketCreateIn(ApiModel):
    category: E.TicketCategory
    subject: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=3, max_length=4000)
    order_number: str | None = Field(default=None, pattern=r"^ORD-\d{4,12}$")
    priority: E.TicketPriority = E.TicketPriority.NORMAL
    escalate: bool = Field(default=False, description="Hand off to a human immediately (ESC-001)")
    escalation_reason: str | None = Field(default=None, max_length=500)
    policy_id: str | None = Field(default=None, pattern=r"^[A-Z]{2,6}-\d{3}$")
    sentiment: E.Sentiment | None = None
    claim: ClaimIn | None = Field(default=None, description="Open a damaged/wrong/missing claim on the order")


class TicketMessageOut(ApiModel):
    sender: str
    body: str
    created_at: datetime


class TicketOut(ApiModel):
    ticket_number: str
    order_number: str | None
    channel: str
    category: str | None
    subject: str | None
    status: str
    priority: str
    escalated: bool
    escalation_reason: str | None
    assigned_to: str
    policy_id_cited: str | None
    contact_count: int
    created_at: datetime
    updated_at: datetime
    claim_number: str | None = None
    expected_response: str | None = None
    messages: list[TicketMessageOut] = []


# ------------------------------------------------------------------------------ approvals --


class ApprovalOut(ApiModel):
    approval_id: int
    ticket_number: str
    order_number: str | None
    approval_type: str | None
    reason: str
    amount: Money | None
    status: str
    requested_at: datetime
    decided_at: datetime | None
    decided_by: int | None
    notes: str | None


class ApprovalDecisionIn(ApiModel):
    decision: Literal["approve", "reject"]
    notes: str | None = Field(default=None, max_length=1000)


class ApprovalDecisionOut(ApiModel):
    approval: ApprovalOut
    refund: RefundOut | None = None
    message: str
