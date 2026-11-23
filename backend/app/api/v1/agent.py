"""Agentic APIs — the only surface the frontend talks to."""

from __future__ import annotations

import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text

from app.agent.observability import AgentQueryService
from app.agent.tools.registry import TOOLS
from app.api.deps import Authorized, ContainerDep, SessionDep
from app.core.config import Settings
from app.core.rate_limit import RedisRateLimiter
from app.core.security import Principal, Scope
from app.schemas.agent import (
    ChatRequest,
    ChatResponse,
    DependencyHealth,
    HealthOut,
    MessageOut,
    PendingActionOut,
    RunOut,
    RunTraceOut,
    SessionOut,
    SessionTraceOut,
    StepOut,
    ToolCatalogEntry,
    ToolInvocationOut,
)
from app.schemas.common import ERROR_RESPONSES, Page, SessionId

router = APIRouter(prefix="/agent", tags=["Agentic APIs"], responses=ERROR_RESPONSES)
Chat = Annotated[Principal, Depends(Authorized(Scope.AGENT_CHAT, bucket="chat"))]
Reader = Annotated[Principal, Depends(Authorized(Scope.AGENT_READ))]


@router.post("/chat", response_model=ChatResponse, summary="Send a message to the support agent")
async def chat(body: ChatRequest, principal: Chat, container: ContainerDep) -> ChatResponse:
    """Runs one agent turn: guardrails -> intent -> dynamic tool use via the Tool APIs -> answer.
    Transactional actions come back as ``requires_confirmation``; nothing is executed until confirmed.
    Replying "yes"/"no" with exactly one pending action confirms/declines it deterministically."""
    return await container.agent.chat(principal, body)


@router.post("/sessions/{session_id}/actions/{action_id}/confirm", response_model=ChatResponse,
             summary="Confirm a pending action")
async def confirm_action(session_id: SessionId, action_id: uuid.UUID, principal: Chat,
                         container: ContainerDep) -> ChatResponse:
    return await container.agent.confirm(principal, session_id, action_id)


@router.post("/sessions/{session_id}/actions/{action_id}/decline", response_model=ChatResponse,
             summary="Decline a pending action")
async def decline_action(session_id: SessionId, action_id: uuid.UUID, principal: Chat,
                         container: ContainerDep) -> ChatResponse:
    return await container.agent.decline(principal, session_id, action_id)


@router.get("/sessions/{session_id}", response_model=SessionOut, summary="Get session information")
async def get_session(session_id: SessionId, principal: Reader, session: SessionDep) -> SessionOut:
    return await AgentQueryService(session, principal).session(session_id)


@router.get("/sessions/{session_id}/messages", response_model=Page[MessageOut], summary="Conversation history")
async def get_messages(session_id: SessionId, principal: Reader, session: SessionDep,
                       page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)) -> Page[MessageOut]:
    return await AgentQueryService(session, principal).messages(session_id, page, page_size)


@router.get("/sessions/{session_id}/actions", response_model=list[PendingActionOut], summary="Proposed actions")
async def get_actions(session_id: SessionId, principal: Reader, session: SessionDep) -> list[PendingActionOut]:
    return await AgentQueryService(session, principal).actions(session_id)


@router.get("/sessions/{session_id}/traces", response_model=SessionTraceOut, summary="Execution traces")
async def get_session_traces(session_id: SessionId, principal: Reader, session: SessionDep) -> SessionTraceOut:
    return await AgentQueryService(session, principal).session_traces(session_id)


@router.get("/runs/{run_id}", response_model=RunOut, summary="Run status and metadata")
async def get_run(run_id: uuid.UUID, principal: Reader, session: SessionDep) -> RunOut:
    return await AgentQueryService(session, principal).run(run_id)


@router.get("/runs/{run_id}/steps", response_model=list[StepOut], summary="Run execution steps")
async def get_run_steps(run_id: uuid.UUID, principal: Reader, session: SessionDep) -> list[StepOut]:
    return await AgentQueryService(session, principal).steps(run_id)


@router.get("/runs/{run_id}/tools", response_model=list[ToolInvocationOut], summary="Tools invoked in a run")
async def get_run_tools(run_id: uuid.UUID, principal: Reader, session: SessionDep) -> list[ToolInvocationOut]:
    return await AgentQueryService(session, principal).tools(run_id)


@router.get("/runs/{run_id}/trace", response_model=RunTraceOut, summary="Full trace of one run")
async def get_run_trace(run_id: uuid.UUID, principal: Reader, session: SessionDep) -> RunTraceOut:
    return await AgentQueryService(session, principal).trace(run_id)


@router.get("/tools", response_model=list[ToolCatalogEntry], summary="Tool catalog available to the agent")
async def tool_catalog(_: Reader) -> list[ToolCatalogEntry]:
    return [ToolCatalogEntry(name=t.name, description=t.description, kind=t.kind, http=t.http,
                             requires_confirmation=t.kind == "proposal", input_schema=t.input_schema())
            for t in TOOLS]


async def dependency_health(container, settings: Settings) -> list[DependencyHealth]:
    deps: list[DependencyHealth] = []
    t0 = time.perf_counter()
    try:
        async with container.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        deps.append(DependencyHealth(name="postgres", status="ok", latency_ms=round((time.perf_counter() - t0) * 1000, 1)))
    except Exception as exc:  # noqa: BLE001
        deps.append(DependencyHealth(name="postgres", status="down", detail=type(exc).__name__))
    kb = container.kb
    deps.append(DependencyHealth(name="knowledge_base", status="ok" if kb.articles else "down",
                                 detail=f"{len(kb.articles)} articles, {len(kb.chunks)} chunks, v{kb.fingerprint}"))
    llm = container.llm
    if not llm.available:
        deps.append(DependencyHealth(name="llm", status="disabled" if settings.llm_provider == "disabled" else "down",
                                     detail=llm.unavailable_reason))
    else:
        state = llm.circuit_state
        deps.append(DependencyHealth(name="llm", status="ok" if state == "closed" else "degraded",
                                     detail=f"{settings.llm_model}; circuit {state}"))
    tool_state = container.tool_client.breaker.state.value
    deps.append(DependencyHealth(name="tool_api", status="ok" if tool_state == "closed" else "degraded",
                                 detail=f"{settings.tool_api_base_url or 'in-process'}; circuit {tool_state}"))
    limiter = container.rate_limiter
    if isinstance(limiter, RedisRateLimiter):
        deps.append(DependencyHealth(name="redis", status="ok" if await limiter.ping() else "degraded",
                                     detail="rate limiter fails open when degraded"))
    else:
        deps.append(DependencyHealth(name="redis", status="disabled", detail="in-memory rate limiter"))
    return deps


@router.get("/health", response_model=HealthOut, summary="Agent and dependency health")
async def agent_health(container: ContainerDep) -> HealthOut:
    deps = await dependency_health(container, container.settings)
    critical = {d.name: d.status for d in deps if d.name in ("postgres", "knowledge_base", "llm")}
    if "down" in critical.values() or critical.get("llm") == "disabled":  # can't serve chat
        overall = "down"
    elif any(d.status == "degraded" for d in deps):
        overall = "degraded"
    else:
        overall = "ok"
    from app import __version__

    return HealthOut(status=overall, version=__version__, dependencies=deps)
