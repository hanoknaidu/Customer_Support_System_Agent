"""Agentic APIs — the only surface the frontend talks to."""

from __future__ import annotations

import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select, text

from app.api.deps import Authorized, ContainerDep, SessionDep
from app.core.config import Settings
from app.core.errors import UpstreamUnavailableError
from app.core.rate_limit import RedisRateLimiter
from app.core.security import Principal, Scope
from app.harness.observability import AgentQueryService
from app.harness.tools.registry import TOOLS
from app.models.kb import KbChunk
from app.schemas.agent import (
    ChatRequest,
    ChatResponse,
    ConversationCreate,
    ConversationOut,
    DependencyHealth,
    HealthOut,
    MessageOut,
    ModelOut,
    PendingActionOut,
    RunOut,
    RunTraceOut,
    SessionOut,
    SessionTraceOut,
    StepOut,
    StreamAccepted,
    ToolCatalogEntry,
    ToolInvocationOut,
)
from app.schemas.common import ERROR_RESPONSES, Page, SessionId
from app.services.chat_stream import SSE_HEADERS, stream_turn
from app.services.conversations import ConversationService

router = APIRouter(prefix="/agent", tags=["Agentic APIs"], responses=ERROR_RESPONSES)
Chat = Annotated[Principal, Depends(Authorized(Scope.AGENT_CHAT, bucket="chat"))]
Reader = Annotated[Principal, Depends(Authorized(Scope.AGENT_READ))]
# Creating/deleting conversations needs chat scope but not the (tighter) chat rate-limit bucket.
Manager = Annotated[Principal, Depends(Authorized(Scope.AGENT_CHAT))]


async def _preflight(container, principal: Principal, body: ChatRequest) -> None:
    """Ownership, deleted-conversation and busy checks, in a short session of their own."""
    async with container.session_factory() as s:
        await ConversationService(s, principal, container.settings).preflight_turn(body.customer_id, body.session_id)


@router.post("/chat", response_model=ChatResponse, summary="Send a message to the support agent")
async def chat(body: ChatRequest, principal: Chat, container: ContainerDep) -> ChatResponse:
    """Runs one agent turn: guardrails -> intent -> dynamic tool use via the Tool APIs -> answer.
    Transactional actions come back as ``requires_confirmation``; nothing is executed until confirmed.
    Replying "yes"/"no" with exactly one pending action confirms/declines it deterministically."""
    await _preflight(container, principal, body)
    return await container.agent.chat(principal, body)


@router.post("/chat/stream", summary="Send a message and stream the turn (Server-Sent Events)",
             response_class=StreamingResponse,
             responses={200: {"content": {"text/event-stream": {}},
                              "description": "Events: `accepted`, `message`, `done`, or `error`. "
                                             "See app/services/chat_stream.py."},
                        409: {"description": "A reply is already being generated in this conversation"},
                        503: {"description": "The assistant is not available (no model configured)"}})
async def chat_stream(body: ChatRequest, principal: Chat, container: ContainerDep) -> StreamingResponse:
    """Same turn as ``POST /agent/chat``, delivered as SSE. Validation, auth, ownership, busy and model
    checks fail *before* the stream opens, as the usual JSON error envelope. Failures during the run
    arrive as an ``error`` event. Closing the connection cancels the run."""
    await _preflight(container, principal, body)
    llm = container.llm
    if not llm.available:
        raise UpstreamUnavailableError("The assistant is not available right now.", code="AGENT_UNAVAILABLE",
                                       details={"reason": llm.unavailable_reason})
    model = llm.resolve(body.model)  # 422 MODEL_NOT_AVAILABLE before the stream opens
    events = stream_turn(lambda: container.agent.chat(principal, body),
                         accepted=StreamAccepted(session_id=body.session_id, model=model.id),
                         session_factory=container.session_factory)
    return StreamingResponse(events, media_type="text/event-stream", headers=SSE_HEADERS)


# ------------------------------------------------------------------------------ conversations


@router.get("/sessions", response_model=Page[ConversationOut], summary="List my conversations")
async def list_conversations(principal: Reader, session: SessionDep, container: ContainerDep,
                             page: int = Query(1, ge=1),
                             page_size: int = Query(50, ge=1, le=200)) -> Page[ConversationOut]:
    """The signed-in customer's open conversations, most recently active first."""
    return await ConversationService(session, principal, container.settings).list(page, page_size)


@router.post("/sessions", response_model=ConversationOut, status_code=201, summary="Start a conversation",
             responses={200: {"model": ConversationOut, "description": "Already exists (idempotent replay)"},
                        409: {"description": "The id belongs to another or a deleted conversation"}})
async def create_conversation(body: ConversationCreate, principal: Manager, session: SessionDep,
                              container: ContainerDep, response: Response) -> ConversationOut:
    out, created = await ConversationService(session, principal, container.settings).create(body.session_id)
    if not created:
        response.status_code = 200
    return out


@router.delete("/sessions/{session_id}", status_code=204, summary="Delete a conversation",
               responses={409: {"description": "A reply is being generated; stop it first"}})
async def delete_conversation(session_id: SessionId, principal: Manager, session: SessionDep,
                              container: ContainerDep) -> Response:
    """Removes the conversation from the customer's list and history and withdraws any action still
    awaiting confirmation in it. The records are kept, closed, for audit and staff traces."""
    await ConversationService(session, principal, container.settings).close(session_id)
    return Response(status_code=204)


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
async def get_messages(session_id: SessionId, principal: Reader, session: SessionDep, container: ContainerDep,
                       page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)) -> Page[MessageOut]:
    titles = {pid: a.title for pid, a in container.kb.articles.items()}
    return await AgentQueryService(session, principal).messages(session_id, page, page_size, titles)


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


@router.get("/models", response_model=list[ModelOut], summary="Models the user can choose")
async def list_models(_: Reader, container: ContainerDep) -> list[ModelOut]:
    """Catalog models enabled in LLM_MODELS. ``available`` is false when the provider has no API key:
    the frontend's model picker shows those disabled. Send an available ``id`` as ``model`` on
    POST /agent/chat; an unavailable one is rejected with 422 MODEL_NOT_AVAILABLE."""
    llm = container.llm
    default = llm.default_model()
    return [ModelOut(id=m.id, label=m.label, provider=m.provider, context_window=m.context_window,
                     available=ok, default=default is not None and m.id == default.id)
            for m, ok in llm.model_options()]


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
    if container.embedder is None:
        deps.append(DependencyHealth(name="vector_index", status="disabled", detail="BM25 only (KB_EMBEDDING_PROVIDER=none)"))
    else:
        try:
            async with container.engine.connect() as conn:
                n = await conn.scalar(select(func.count()).select_from(KbChunk)
                                      .where(KbChunk.embedding_model == container.embedder.model_name))
            deps.append(DependencyHealth(name="vector_index", status="ok" if n else "degraded",
                                         detail=f"{n} chunks ({container.embedder.model_name})" if n
                                         else "not ingested: run python -m scripts.ingest_kb (BM25 fallback active)"))
        except Exception as exc:  # noqa: BLE001
            deps.append(DependencyHealth(name="vector_index", status="degraded", detail=type(exc).__name__))
    llm = container.llm
    if not llm.available:
        deps.append(DependencyHealth(name="llm", status="disabled" if settings.llm_provider == "disabled" else "down",
                                     detail=llm.unavailable_reason))
    else:
        providers = llm.provider_status()
        open_circuits = [p for p, v in providers.items() if v["configured"] and v["circuit"] != "closed"]
        detail = "; ".join(f"{p}: {'circuit ' + v['circuit'] if v['configured'] else 'no key'}"
                           f"{' (' + ', '.join(v['models']) + ')' if v['models'] else ''}" for p, v in providers.items())
        deps.append(DependencyHealth(name="llm", status="degraded" if open_circuits else "ok", detail=detail))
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
