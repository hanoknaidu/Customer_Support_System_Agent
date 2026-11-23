"""Tool APIs — customers. ``{customer_id}`` is a public reference (``CUST1001``) or ``me``."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import Authorized, service_context
from app.core.security import Scope
from app.domain import enums as E
from app.schemas.commerce import AccountSummaryOut, AddressOut, CustomerOut, OrderSummaryOut
from app.schemas.common import ERROR_RESPONSES, CustomerRef, Page, parse_customer_ref
from app.schemas.transactions import TicketOut
from app.services.orders import CustomerService
from app.services.platform import ServiceContext

router = APIRouter(prefix="/customers", tags=["Tool APIs: Customers"], responses=ERROR_RESPONSES)
Ctx = Annotated[ServiceContext, Depends(service_context(Authorized(Scope.CUSTOMERS_READ)))]
OrdersCtx = Annotated[ServiceContext, Depends(service_context(Authorized(Scope.ORDERS_READ)))]
TicketsCtx = Annotated[ServiceContext, Depends(service_context(Authorized(Scope.TICKETS_READ)))]


def _cid(ctx: ServiceContext, ref: str) -> int:
    if ref == "me":
        if ctx.principal.customer_id is None:
            from app.core.errors import BadRequestError
            raise BadRequestError("'me' requires a customer-bound token.", code="NO_CUSTOMER_CONTEXT")
        return ctx.principal.customer_id
    return parse_customer_ref(ref)


@router.get("/{customer_id}", response_model=CustomerOut, summary="Get customer details")
async def get_customer(customer_id: CustomerRef, ctx: Ctx) -> CustomerOut:
    return await CustomerService(ctx).profile(_cid(ctx, customer_id))


@router.get("/{customer_id}/account", response_model=AccountSummaryOut, summary="Get account summary")
async def get_account(customer_id: CustomerRef, ctx: Ctx) -> AccountSummaryOut:
    """Loyalty tier, store-credit balance, masked payment methods, order and open-ticket counts."""
    return await CustomerService(ctx).account(_cid(ctx, customer_id))


@router.get("/{customer_id}/addresses", response_model=list[AddressOut], summary="List saved addresses")
async def get_addresses(customer_id: CustomerRef, ctx: Ctx) -> list[AddressOut]:
    return await CustomerService(ctx).addresses(_cid(ctx, customer_id))


@router.get("/{customer_id}/orders", response_model=Page[OrderSummaryOut], summary="List customer orders")
async def list_orders(
    customer_id: CustomerRef, ctx: OrdersCtx,
    status: E.OrderStatus | None = None,
    placed_from: datetime | None = Query(None, description="Inclusive lower bound on placed_at"),
    placed_to: datetime | None = Query(None, description="Exclusive upper bound on placed_at"),
    sort: str | None = Query(None, description="placed_at | order_value | status, prefix '-' for desc",
                             examples=["-placed_at"]),
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
) -> Page[OrderSummaryOut]:
    return await CustomerService(ctx).orders(_cid(ctx, customer_id), status=status, placed_from=placed_from,
                                             placed_to=placed_to, sort=sort, page=page, page_size=page_size)


@router.get("/{customer_id}/tickets", response_model=Page[TicketOut], summary="List support tickets")
async def list_tickets(
    customer_id: CustomerRef, ctx: TicketsCtx, status: E.TicketStatus | None = None,
    sort: str | None = Query(None, description="created_at | updated_at | priority, prefix '-' for desc"),
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
) -> Page[TicketOut]:
    return await CustomerService(ctx).tickets(_cid(ctx, customer_id), status=status, sort=sort, page=page,
                                              page_size=page_size)
