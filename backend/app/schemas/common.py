"""Shared schema primitives: money, pagination envelope, error envelope, business-key formats."""

from __future__ import annotations

import re
from typing import Annotated, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.core.errors import BadRequestError

T = TypeVar("T")

CUSTOMER_REF_OFFSET = 1000  # CUST1001 <-> customer_id 1 (public ref, not the surrogate key)
_CUSTOMER_REF = re.compile(r"^CUST(\d{4,10})$")

OrderNumber = Annotated[str, StringConstraints(pattern=r"^ORD-\d{4,12}$", strip_whitespace=True, to_upper=True)]
CustomerRef = Annotated[str, StringConstraints(pattern=r"^(CUST\d{4,10}|me)$", strip_whitespace=True)]
SessionId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{6,64}$")]


def customer_ref(customer_id: int) -> str:
    return f"CUST{customer_id + CUSTOMER_REF_OFFSET}"


def parse_customer_ref(ref: str) -> int:
    m = _CUSTOMER_REF.match(ref)
    if not m or int(m.group(1)) <= CUSTOMER_REF_OFFSET:
        raise BadRequestError("Invalid customer id format; expected e.g. CUST1001.", code="INVALID_CUSTOMER_ID")
    return int(m.group(1)) - CUSTOMER_REF_OFFSET


class ApiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True, use_enum_values=True)


class Money(ApiModel):
    amount_cents: int
    currency: str = "USD"
    display: str = Field(description="Pre-formatted for display, e.g. '$60.00'. Never re-derive amounts.")

    @classmethod
    def of(cls, cents: int | None, currency: str = "USD") -> Money | None:
        if cents is None:
            return None
        sign = "-" if cents < 0 else ""
        return cls(amount_cents=cents, currency=currency, display=f"{sign}${abs(cents) / 100:,.2f}")


class Page(ApiModel, Generic[T]):
    items: list[T]
    page: int
    page_size: int
    total: int
    has_next: bool


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str | None = None
    details: object | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class PolicyDecision(ApiModel):
    """Common shape of every eligibility answer the Tool APIs return."""

    eligible: bool
    verdict: str
    policy_ids: list[str]
    reasons: list[str]
    next_steps: list[str] = []
    agent_can_approve: bool = False
    requires_human_approval: bool = False
    escalate: bool = False


ERROR_RESPONSES: dict[int | str, dict] = {
    401: {"model": ErrorResponse, "description": "Missing or invalid token"},
    403: {"model": ErrorResponse, "description": "Insufficient scope"},
    404: {"model": ErrorResponse, "description": "Not found (or not owned by the caller)"},
    422: {"model": ErrorResponse, "description": "Validation or business-rule failure"},
    429: {"model": ErrorResponse, "description": "Rate limited"},
}
