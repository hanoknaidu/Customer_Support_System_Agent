"""Tool APIs — orders, fulfillment, payments, eligibility checks (GET, read-only) and transactional
POSTs (idempotent, re-validated server-side, audited)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.deps import Authorized, IdempotencyKey, service_context
from app.core.security import Scope
from app.domain import enums as E
from app.schemas import commerce as S
from app.schemas.common import ERROR_RESPONSES, OrderNumber
from app.schemas.transactions import (
    CancellationRequestIn,
    CancellationResultOut,
    DelayCreditRequestIn,
    RefundOut,
    RefundRequestIn,
    RefundRequestResultOut,
    ReturnCreatedOut,
    ReturnOut,
    ReturnRequestIn,
    StoreCreditOut,
)
from app.services.orders import OrderService
from app.services.platform import IdempotencyService, ServiceContext
from app.services.transactions import CancellationService, CreditService, RefundService, ReturnService

router = APIRouter(prefix="/orders", tags=["Tool APIs: Orders"], responses=ERROR_RESPONSES)
Read = Annotated[ServiceContext, Depends(service_context(Authorized(Scope.ORDERS_READ)))]
ReasonQ = Annotated[E.ReturnReason, Query(description="Customer's reason; store-fault reasons change the rules")]


@router.get("/{order_id}", response_model=S.OrderDetailOut, summary="Get order details")
async def get_order(order_id: OrderNumber, ctx: Read) -> S.OrderDetailOut:
    return await OrderService(ctx).details(order_id)


@router.get("/{order_id}/status", response_model=S.OrderStatusOut, summary="Get order status")
async def get_status(order_id: OrderNumber, ctx: Read) -> S.OrderStatusOut:
    return await OrderService(ctx).status(order_id)


@router.get("/{order_id}/tracking", response_model=S.TrackingOut, summary="Get shipment tracking")
async def get_tracking(order_id: OrderNumber, ctx: Read) -> S.TrackingOut:
    return await OrderService(ctx).tracking(order_id)


@router.get("/{order_id}/delivery-estimate", response_model=S.DeliveryEstimateOut,
            summary="Get delivery estimate and delay-credit eligibility")
async def get_delivery_estimate(order_id: OrderNumber, ctx: Read) -> S.DeliveryEstimateOut:
    return await OrderService(ctx).delivery_estimate(order_id)


@router.get("/{order_id}/items", response_model=list[S.OrderItemOut], summary="Get order items")
async def get_items(order_id: OrderNumber, ctx: Read) -> list[S.OrderItemOut]:
    return await OrderService(ctx).items(order_id)


@router.get("/{order_id}/payment", response_model=S.PaymentOut, summary="Get payment information")
async def get_payment(order_id: OrderNumber, ctx: Read) -> S.PaymentOut:
    return await OrderService(ctx).payment(order_id)


@router.get("/{order_id}/history", response_model=list[S.HistoryEntryOut], summary="Get order status history")
async def get_history(order_id: OrderNumber, ctx: Read) -> list[S.HistoryEntryOut]:
    return await OrderService(ctx).history(order_id)


@router.get("/{order_id}/invoice", response_model=S.InvoiceOut, summary="Get invoice")
async def get_invoice(order_id: OrderNumber, ctx: Read) -> S.InvoiceOut:
    return await OrderService(ctx).invoice(order_id)


@router.get("/{order_id}/refund-eligibility", response_model=S.RefundEligibilityOut,
            summary="Check refund eligibility (read-only)")
async def refund_eligibility(order_id: OrderNumber, ctx: Read,
                             reason: ReasonQ = E.ReturnReason.CHANGE_OF_MIND) -> S.RefundEligibilityOut:
    """Policy verdict (REF-001/002/003, PAY-004, RET-002/008, SHIP-006, DMG-001). Never issues a refund."""
    return await OrderService(ctx).refund_eligibility(order_id, reason)


@router.get("/{order_id}/return-eligibility", response_model=S.ReturnEligibilityOut,
            summary="Check return eligibility per item (read-only)")
async def return_eligibility(order_id: OrderNumber, ctx: Read,
                             reason: ReasonQ = E.ReturnReason.CHANGE_OF_MIND) -> S.ReturnEligibilityOut:
    return await OrderService(ctx).return_eligibility(order_id, reason)


@router.get("/{order_id}/cancellation-eligibility", response_model=S.CancellationEligibilityOut,
            summary="Check cancellation eligibility (read-only)")
async def cancellation_eligibility(order_id: OrderNumber, ctx: Read) -> S.CancellationEligibilityOut:
    return await OrderService(ctx).cancellation_eligibility(order_id)


@router.get("/{order_id}/refunds", response_model=list[RefundOut], summary="List refund records")
async def list_refunds(order_id: OrderNumber, ctx: Read) -> list[RefundOut]:
    return await OrderService(ctx).refunds(order_id)


@router.get("/{order_id}/returns", response_model=list[ReturnOut], summary="List return records")
async def list_returns(order_id: OrderNumber, ctx: Read) -> list[ReturnOut]:
    return await OrderService(ctx).returns(order_id)


# ---------------------------------------------------------------------------- writes -------


async def _idempotent(ctx: ServiceContext, key: str | None, operation: str, payload: dict[str, Any],
                      fn: Callable[[], Awaitable[tuple[int, BaseModel]]]) -> JSONResponse:
    async def run() -> tuple[int, dict[str, Any]]:
        status, model = await fn()
        return status, model.model_dump(mode="json")

    status, body, replayed = await IdempotencyService(ctx).execute(key, operation, payload, run)
    return JSONResponse(status_code=status, content=body,
                        headers={"Idempotent-Replayed": "true"} if replayed else None)


@router.post("/{order_id}/refunds", status_code=201, summary="Request a refund (idempotent)",
             response_model=RefundRequestResultOut,
             responses={202: {"model": RefundRequestResultOut, "description": "Queued for human approval (> $100)"}})
async def create_refund(
    order_id: OrderNumber, body: RefundRequestIn,
    ctx: Annotated[ServiceContext, Depends(service_context(Authorized(Scope.REFUNDS_WRITE)))],
    key: IdempotencyKey = None,
) -> JSONResponse:
    """Re-validates eligibility. Change-of-mind refunds require a received return; store-fault refunds
    require photo evidence. Order value over $100 -> 202 with an approval ticket instead of a refund."""
    return await _idempotent(ctx, key, f"refund:{order_id}", body.model_dump(mode="json"),
                             lambda: RefundService(ctx).request(order_id, body))


@router.post("/{order_id}/returns", status_code=201, response_model=ReturnCreatedOut,
             summary="Create a return / RMA (idempotent)")
async def create_return(
    order_id: OrderNumber, body: ReturnRequestIn,
    ctx: Annotated[ServiceContext, Depends(service_context(Authorized(Scope.RETURNS_WRITE)))],
    key: IdempotencyKey = None,
) -> JSONResponse:
    return await _idempotent(ctx, key, f"return:{order_id}", body.model_dump(mode="json"),
                             lambda: ReturnService(ctx).create(order_id, body))


@router.post("/{order_id}/cancellation", response_model=CancellationResultOut,
             summary="Cancel an unshipped order (idempotent)")
async def cancel_order(
    order_id: OrderNumber, body: CancellationRequestIn,
    ctx: Annotated[ServiceContext, Depends(service_context(Authorized(Scope.ORDERS_CANCEL)))],
    key: IdempotencyKey = None,
) -> JSONResponse:
    return await _idempotent(ctx, key, f"cancel:{order_id}", body.model_dump(mode="json"),
                             lambda: CancellationService(ctx).cancel(order_id, body))


@router.post("/{order_id}/delay-credits", status_code=201, response_model=StoreCreditOut,
             summary="Grant the DELAY-001 goodwill credit (idempotent)")
async def create_delay_credit(
    order_id: OrderNumber,
    ctx: Annotated[ServiceContext, Depends(service_context(Authorized(Scope.CREDITS_WRITE)))],
    body: DelayCreditRequestIn | None = None, key: IdempotencyKey = None,
) -> JSONResponse:
    return await _idempotent(ctx, key, f"delay_credit:{order_id}", (body or DelayCreditRequestIn()).model_dump(),
                             lambda: CreditService(ctx).grant_delay_credit(order_id))
