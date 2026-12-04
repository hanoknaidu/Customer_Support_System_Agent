"""Token issuance. Customers verify with order number + checkout email (ACCT-001)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import Authorized, ContainerDep, SessionDep, limit_auth
from app.core.errors import AuthenticationError, ForbiddenError, NotFoundError
from app.core.logging import get_logger
from app.core.security import CUSTOMER_SCOPES, STAFF_SCOPES, Principal, Scope
from app.domain.enums import CustomerStatus
from app.repositories.commerce import CustomerRepository, StaffRepository
from app.schemas.common import ERROR_RESPONSES, customer_ref
from app.schemas.platform import MeOut, TokenRequest, TokenResponse
from app.services.conversations import require_customer

router = APIRouter(prefix="/auth", tags=["Auth"], responses=ERROR_RESPONSES)
log = get_logger(__name__)


@router.post("/token", response_model=TokenResponse, summary="Issue an access token",
             dependencies=[Depends(limit_auth)])
async def issue_token(body: TokenRequest, session: SessionDep, container: ContainerDep) -> TokenResponse:
    """``order_verification``: order number + the email used at checkout -> customer token scoped to the
    Agentic APIs only. ``dev_staff``: development-only staff login (disabled unless AUTH_DEV_STAFF_LOGIN)."""
    tokens = container.tokens
    if body.grant_type == "dev_staff":
        if not container.settings.auth_dev_staff_login:
            raise ForbiddenError("Staff dev login is disabled.", code="GRANT_DISABLED")
        staff = await StaffRepository(session).get_by_email(str(body.staff_email))
        if staff is None or not staff.is_active:
            raise AuthenticationError("Invalid credentials.", code="INVALID_CREDENTIALS")
        token, ttl = tokens.issue_staff_token(staff.staff_id)
        return TokenResponse(access_token=token, expires_in=ttl, role="staff", staff_id=staff.staff_id,
                             scopes=sorted(STAFF_SCOPES))

    customer = await CustomerRepository(session).first_order_match(str(body.order_number), str(body.email))
    if customer is None:
        # Same response whether the order or the email is wrong: no account enumeration (ACCT-001).
        log.info("verification_failed")
        raise AuthenticationError("We couldn't verify those details.", code="VERIFICATION_FAILED")
    if customer.status in (CustomerStatus.LOCKED, CustomerStatus.CLOSED, CustomerStatus.SUSPENDED):
        raise ForbiddenError("This account can't sign in. Please contact support.", code="ACCOUNT_RESTRICTED")
    token, ttl = tokens.issue_customer_token(customer.customer_id)
    return TokenResponse(access_token=token, expires_in=ttl, role="customer",
                         customer_id=customer_ref(customer.customer_id), scopes=sorted(CUSTOMER_SCOPES))



@router.get("/me", response_model=MeOut, summary="The signed-in customer")
async def me(principal: Annotated[Principal, Depends(Authorized(Scope.AGENT_READ))],
             session: SessionDep) -> MeOut:
    """Name and email for the chat UI's account panel. Customer tokens only."""
    customer = await CustomerRepository(session).get(require_customer(principal))
    if customer is None:
        raise NotFoundError("Customer not found.", code="CUSTOMER_NOT_FOUND")
    return MeOut(customer_id=customer_ref(customer.customer_id), first_name=customer.first_name,
                 last_name=customer.last_name, email=customer.email)
