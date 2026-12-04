"""Application factory. ``uvicorn app.main:app`` for production; ``create_app(...)`` for tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app import __version__
from app.api.deps import Container
from app.api.v1 import agent as agent_api
from app.api.v1 import auth as auth_api
from app.api.v1.tools import catalog, customers, orders
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware
from app.core.rate_limit import build_rate_limiter
from app.core.security import TokenService
from app.db.session import build_engine, build_session_factory
from app.harness.gateway import LLMClient, build_llm
from app.harness.graph import build_graph
from app.harness.rag.embeddings import Embedder, build_embedder
from app.harness.rag.knowledge_base import KnowledgeBase
from app.harness.rag.retriever import HybridRetriever
from app.harness.service import AgentService
from app.harness.tools.client import ToolApiClient, build_tool_http_client

log = get_logger(__name__)

TAGS = [
    {"name": "Agentic APIs", "description": "Frontend-facing. Manage conversations (sessions), chat with the "
                                           "agent (JSON or SSE stream), confirm actions, inspect runs, steps, "
                                           "tool invocations and health."},
    {"name": "Tool APIs: Customers", "description": "Called by the agent (delegated token) or staff."},
    {"name": "Tool APIs: Orders", "description": "Order, fulfillment, payment, eligibility (GET, read-only) and "
                                                "transactional POSTs (idempotent, re-validated, audited)."},
    {"name": "Tool APIs: Products"}, {"name": "Tool APIs: Knowledge Base"}, {"name": "Tool APIs: Support Tickets"},
    {"name": "Staff: Approvals", "description": "Human approval queue for actions over the $100 agent limit."},
    {"name": "Auth"}, {"name": "Platform"},
]


def _placeholders(s: Settings) -> dict[str, str]:
    return {"STORE_NAME": s.store_name, "SUPPORT_EMAIL": s.support_email, "SUPPORT_PHONE": s.support_phone,
            "SUPPORT_HOURS": s.support_hours, "RETURNS_PORTAL_URL": s.returns_portal_url,
            "WEBSITE_URL": s.website_url, "SLA": s.support_sla, "FREE_SHIPPING_THRESHOLD": s.free_shipping_threshold}


def create_app(settings: Settings | None = None, *, llm: LLMClient | None = None,
               embedder: Embedder | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        kb = KnowledgeBase(settings.kb_path, _placeholders(settings)).load()
        tokens = TokenService(settings)
        limiter = build_rate_limiter(settings.redis_url)
        model = llm or build_llm(settings)
        emb = embedder if embedder is not None else build_embedder(settings)
        retriever = HybridRetriever(kb, settings, embedder=emb, session_factory=session_factory)
        http, in_process = build_tool_http_client(settings, app)
        tool_client = ToolApiClient(http, settings, in_process=in_process)
        agent = AgentService(session_factory=session_factory, settings=settings, llm=model, tool_client=tool_client,
                             tokens=tokens, graph=build_graph())
        app.state.container = Container(settings=settings, engine=engine, session_factory=session_factory,
                                        tokens=tokens, rate_limiter=limiter, kb=kb, llm=model,
                                        tool_client=tool_client, agent=agent, retriever=retriever, embedder=emb)
        default = model.default_model()
        log.info("startup", environment=settings.environment, llm=settings.llm_provider,
                 models=[m.id for m in model.models()], default_model=default.id if default else None,
                 embeddings=emb.model_name if emb else "none", tool_api=settings.tool_api_base_url or "in-process")
        try:
            yield
        finally:
            await agent.drain(wait_s=10)  # let in-flight history summaries finish
            await tool_client.aclose()
            await limiter.close()
            await engine.dispose()
            log.info("shutdown")

    app = FastAPI(
        title="Agentic Customer Support API", version=__version__, lifespan=lifespan, openapi_tags=TAGS,
        description="Two API tiers: **Tool APIs** (business operations the agent invokes as tools) and "
                    "**Agentic APIs** (what the frontend calls). The agent never touches the database; "
                    "it calls the Tool APIs with a short-lived delegated token.",
        docs_url="/docs", redoc_url="/redoc",
    )
    register_exception_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    if settings.cors_allow_origins:
        app.add_middleware(CORSMiddleware, allow_origins=settings.cors_allow_origins, allow_credentials=False,
                           allow_methods=["GET", "POST", "DELETE"], allow_headers=["Authorization", "Content-Type",
                                                                         "Idempotency-Key", "X-Request-ID"],
                           expose_headers=["X-Request-ID", "Retry-After"])

    v1 = APIRouter(prefix="/api/v1")
    v1.include_router(auth_api.router)
    v1.include_router(agent_api.router)
    v1.include_router(customers.router)
    v1.include_router(orders.router)
    v1.include_router(catalog.products)
    v1.include_router(catalog.kb)
    v1.include_router(catalog.tickets)
    v1.include_router(catalog.approvals)
    app.include_router(v1)

    @app.get("/healthz", tags=["Platform"], summary="Liveness")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", tags=["Platform"], summary="Readiness (database + knowledge base)")
    async def readyz() -> JSONResponse:
        deps = await agent_api.dependency_health(app.state.container, settings)
        ready = all(d.status == "ok" for d in deps if d.name in ("postgres", "knowledge_base"))
        return JSONResponse(status_code=200 if ready else 503,
                            content={"status": "ready" if ready else "not_ready",
                                     "dependencies": [d.model_dump() for d in deps]})

    @app.get("/metrics", tags=["Platform"], summary="Prometheus metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()
