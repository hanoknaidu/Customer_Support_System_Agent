"""Schemas for auth and knowledge-base endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import EmailStr, Field, model_validator

from app.schemas.common import ApiModel, OrderNumber


class TokenRequest(ApiModel):
    """``order_verification`` implements ACCT-001: order number + checkout email.
    ``dev_staff`` mints a staff token by email and only works when AUTH_DEV_STAFF_LOGIN=true."""

    grant_type: Literal["order_verification", "dev_staff"] = "order_verification"
    order_number: OrderNumber | None = None
    email: EmailStr | None = None
    staff_email: EmailStr | None = None

    @model_validator(mode="after")
    def _check(self) -> TokenRequest:
        if self.grant_type == "order_verification" and not (self.order_number and self.email):
            raise ValueError("order_number and email are required for order_verification")
        if self.grant_type == "dev_staff" and not self.staff_email:
            raise ValueError("staff_email is required for dev_staff")
        return self


class TokenResponse(ApiModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    role: str
    customer_id: str | None = None
    staff_id: int | None = None
    scopes: list[str]


class KbSearchHit(ApiModel):
    policy_id: str
    title: str
    category: str
    section: str
    text: str
    score: float
    agent_reference_only: bool = Field(description="Internal guidance: never quote verbatim to customers")
    summary: str | None = Field(default=None, description="The article's Summary, when this hit is another section")


class KbSearchOut(ApiModel):
    query: str
    mode: str = Field(description="hybrid | bm25 | bm25_fallback | bm25_not_ingested | no_match")
    results: list[KbSearchHit]
    note: str | None = None


class KbArticleOut(ApiModel):
    policy_id: str
    title: str
    category: str
    tags: list[str]
    related: list[str]
    agent_reference_only: bool
    last_updated: str | None
    body: str


class KbArticleSummary(ApiModel):
    policy_id: str
    title: str
    category: str


class MeOut(ApiModel):
    """The signed-in customer, for the frontend's account panel."""

    customer_id: str
    first_name: str
    last_name: str
    email: str
