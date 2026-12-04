"""Tool APIs — products, knowledge base, support tickets and the staff approval queue."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse

from app.api.deps import Authorized, ContainerDep, IdempotencyKey, service_context
from app.core.errors import NotFoundError
from app.core.security import Scope
from app.domain import enums as E
from app.repositories.commerce import CatalogRepository
from app.schemas.commerce import CategoryOut, ProductOut
from app.schemas.common import ERROR_RESPONSES, Money, Page
from app.schemas.platform import KbArticleOut, KbArticleSummary, KbSearchHit, KbSearchOut
from app.schemas.transactions import (
    ApprovalDecisionIn,
    ApprovalDecisionOut,
    ApprovalOut,
    TicketCreateIn,
    TicketOut,
)
from app.services.platform import IdempotencyService, ServiceContext
from app.services.support import ApprovalService, TicketService

products = APIRouter(prefix="/products", tags=["Tool APIs: Products"], responses=ERROR_RESPONSES)
kb = APIRouter(prefix="/kb", tags=["Tool APIs: Knowledge Base"], responses=ERROR_RESPONSES)
tickets = APIRouter(prefix="/support-tickets", tags=["Tool APIs: Support Tickets"], responses=ERROR_RESPONSES)
approvals = APIRouter(prefix="/approvals", tags=["Staff: Approvals"], responses=ERROR_RESPONSES)

ProductsCtx = Annotated[ServiceContext, Depends(service_context(Authorized(Scope.PRODUCTS_READ)))]


def _product(p) -> ProductOut:
    return ProductOut(
        sku=p.sku, title=p.title, description=p.description, brand=p.brand, category=p.category.slug,
        price=Money.of(p.price_cents), in_stock=p.stock_quantity > 0, stock_quantity=p.stock_quantity,
        restock_eta=p.restock_eta, returnable=p.is_returnable and not p.is_final_sale, final_sale=p.is_final_sale,
        return_policy_class=p.category.return_policy_class.value, restocking_fee_pct=p.restocking_fee_pct,
        warranty_months=p.warranty_months, warranty_type=p.warranty_type.value if p.warranty_type else None,
        variants=[v.variant_name for v in p.variants])


@products.get("", response_model=Page[ProductOut], summary="Search products")
async def search_products(
    ctx: ProductsCtx, q: str | None = Query(None, max_length=100), category: str | None = Query(None, max_length=60),
    in_stock: bool | None = None, sort: str | None = Query(None, description="title | price | sku, '-' for desc"),
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
) -> Page[ProductOut]:
    rows, total = await CatalogRepository(ctx.session).search(q=q, category=category, in_stock=in_stock, sort=sort,
                                                              page=page, page_size=page_size)
    return Page(items=[_product(p) for (p,) in rows], page=page, page_size=page_size, total=total,
                has_next=page * page_size < total)


@products.get("/categories", response_model=list[CategoryOut], summary="List categories")
async def list_categories(ctx: ProductsCtx) -> list[CategoryOut]:
    return [CategoryOut(slug=c.slug, name=c.name, return_policy_class=c.return_policy_class.value,
                        default_returnable=c.default_returnable)
            for c in await CatalogRepository(ctx.session).categories()]


@products.get("/{sku}", response_model=ProductOut, summary="Get product by SKU")
async def get_product(sku: Annotated[str, Path(max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
                      ctx: ProductsCtx) -> ProductOut:
    p = await CatalogRepository(ctx.session).get_by_sku(sku)
    if p is None:
        raise NotFoundError("Product not found.", code="PRODUCT_NOT_FOUND")
    return _product(p)


# ---------------------------------------------------------------------------- knowledge base


@kb.get("/search", response_model=KbSearchOut, summary="Search the policy knowledge base")
async def kb_search(
    container: ContainerDep, _: Annotated[object, Depends(Authorized(Scope.KB_READ))],
    q: str = Query(min_length=2, max_length=300), category: str | None = Query(None, max_length=60),
    limit: int | None = Query(None, ge=1, le=10, description="Defaults to KB_DEFAULT_TOP_K"),
) -> KbSearchOut:
    """Hybrid retrieval (pgvector + BM25, reciprocal rank fusion). Falls back to BM25 if vector search
    is unavailable; returns no results when nothing clears the relevance threshold."""
    res = await container.retriever.search(q, top_k=limit or container.settings.kb_default_top_k, category=category)
    note = ("No policy matched this question. Do not guess; say you cannot confirm it and offer a ticket."
            if not res.hits else None)
    return KbSearchOut(query=q, mode=res.mode, note=note, results=[
        KbSearchHit(policy_id=h.policy_id, title=h.title, category=h.category, section=h.section, text=h.text,
                    score=h.score, agent_reference_only=h.agent_reference_only, summary=h.summary)
        for h in res.hits])


@kb.get("/articles", response_model=list[KbArticleSummary], summary="List policy articles")
async def kb_list(container: ContainerDep, _: Annotated[object, Depends(Authorized(Scope.KB_READ))],
                  category: str | None = None) -> list[KbArticleSummary]:
    return [KbArticleSummary(policy_id=a.policy_id, title=a.title, category=a.category)
            for a in sorted(container.kb.articles.values(), key=lambda a: a.policy_id)
            if category is None or a.category == category]


@kb.get("/articles/{policy_id}", response_model=KbArticleOut, summary="Get a policy article")
async def kb_article(policy_id: Annotated[str, Path(pattern=r"^[A-Za-z]{2,6}-\d{3}$")], container: ContainerDep,
                     _: Annotated[object, Depends(Authorized(Scope.KB_READ))]) -> KbArticleOut:
    a = container.kb.get(policy_id)
    if a is None:
        raise NotFoundError("Policy article not found.", code="POLICY_NOT_FOUND")
    return KbArticleOut(policy_id=a.policy_id, title=a.title, category=a.category, tags=a.tags, related=a.related,
                        agent_reference_only=a.agent_reference_only, last_updated=a.last_updated, body=a.body)


# ---------------------------------------------------------------------------- tickets ------


@tickets.post("", status_code=201, response_model=TicketOut, summary="Create a support ticket / escalation",
              responses={200: {"model": TicketOut, "description": "Repeat contact: existing ticket updated (ESC-005)"}})
async def create_ticket(
    body: TicketCreateIn,
    ctx: Annotated[ServiceContext, Depends(service_context(Authorized(Scope.TICKETS_WRITE)))],
    key: IdempotencyKey = None,
) -> JSONResponse:
    """Opens a ticket (optionally with a damaged/wrong/missing claim) or escalates to a human.
    Idempotency-Key is optional here; when present, retries return the original ticket."""
    async def run():
        status, model = await TicketService(ctx).create(body)
        return status, model.model_dump(mode="json")

    if key is None:
        status, payload = await run()
        return JSONResponse(status_code=status, content=payload)
    status, payload, replayed = await IdempotencyService(ctx).execute(key, "ticket:create",
                                                                     body.model_dump(mode="json"), run)
    return JSONResponse(status_code=status, content=payload,
                        headers={"Idempotent-Replayed": "true"} if replayed else None)


@tickets.get("/{ticket_number}", response_model=TicketOut, summary="Get a support ticket")
async def get_ticket(ticket_number: Annotated[str, Path(pattern=r"^TKT-\d{3,12}$")],
                     ctx: Annotated[ServiceContext, Depends(service_context(Authorized(Scope.TICKETS_READ)))]) -> TicketOut:
    return await TicketService(ctx).get(ticket_number)


# ---------------------------------------------------------------------------- approvals ----


@approvals.get("", response_model=Page[ApprovalOut], summary="List the human approval queue (staff)")
async def list_approvals(
    ctx: Annotated[ServiceContext, Depends(service_context(Authorized(Scope.APPROVALS_READ)))],
    status: E.ApprovalStatus | None = E.ApprovalStatus.PENDING,
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
) -> Page[ApprovalOut]:
    return await ApprovalService(ctx).list(status, page, page_size)


@approvals.post("/{approval_id}/decision", response_model=ApprovalDecisionOut, summary="Approve or reject (staff)")
async def decide_approval(
    approval_id: int, body: ApprovalDecisionIn,
    ctx: Annotated[ServiceContext, Depends(service_context(Authorized(Scope.APPROVALS_DECIDE)))],
) -> ApprovalDecisionOut:
    """Enforces the staff member's approval_limit_cents; approving an executable refund issues it."""
    return await ApprovalService(ctx).decide(approval_id, body)
