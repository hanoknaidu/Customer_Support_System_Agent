"""FastAPI dependency wiring: container, DB session, authentication, scopes, rate limits, context.

No ``from __future__ import annotations`` here: FastAPI must evaluate the closure-scoped
``Depends(principal_dep)`` annotation in :func:`service_context` eagerly.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Any

import structlog
from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AuthenticationError, RateLimitedError
from app.core.rate_limit import RateLimiter
from app.core.security import Principal, TokenService
from app.db.session import session_scope
from app.harness.gateway import LLMClient
from app.harness.rag.embeddings import Embedder
from app.harness.rag.knowledge_base import KnowledgeBase
from app.harness.rag.retriever import HybridRetriever
from app.harness.service import AgentService
from app.harness.tools.client import ToolApiClient
from app.services.platform import ServiceContext, utcnow

_bearer = HTTPBearer(auto_error=False, description="JWT issued by POST /api/v1/auth/token")


@dataclass
class Container:
    settings: Settings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    tokens: TokenService
    rate_limiter: RateLimiter
    kb: KnowledgeBase
    llm: LLMClient
    tool_client: ToolApiClient
    agent: AgentService
    retriever: HybridRetriever
    embedder: Embedder | None = None


def get_container(request: Request) -> Container:
    return request.app.state.container


ContainerDep = Annotated[Container, Depends(get_container)]


async def get_session(container: ContainerDep) -> AsyncIterator[AsyncSession]:
    async for s in session_scope(container.session_factory):
        yield s


SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _rate_limit(request: Request, container: Container, key: str, bucket: str, per_minute: int) -> None:
    s = container.settings
    if not s.rate_limit_enabled:
        return
    result = await container.rate_limiter.hit(f"{bucket}:{key}", per_minute, 60)
    request.scope.setdefault("state", {})["rate_limit"] = result
    if not result.allowed:
        raise RateLimitedError(headers={"Retry-After": str(result.reset_after_s)},
                               details={"limit_per_minute": per_minute, "retry_after_s": result.reset_after_s})


class Authorized:
    """Authenticate the bearer token, require scopes, and apply the bucket's rate limit."""

    def __init__(self, *scopes: str, bucket: str = "api") -> None:
        self.scopes = scopes
        self.bucket = bucket

    async def __call__(
        self, request: Request, container: ContainerDep,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> Principal:
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise AuthenticationError()
        principal = container.tokens.decode(credentials.credentials)
        structlog.contextvars.bind_contextvars(principal=principal.subject)
        principal.require_scope(*self.scopes)
        s = container.settings
        per_minute = s.rate_limit_chat_per_minute if self.bucket == "chat" else s.rate_limit_api_per_minute
        await _rate_limit(request, container, principal.rate_limit_key, self.bucket, per_minute)
        request.state.principal = principal
        return principal


async def limit_auth(request: Request, container: ContainerDep) -> None:
    ip = request.client.host if request.client else "unknown"
    await _rate_limit(request, container, ip, "auth", container.settings.rate_limit_auth_per_minute)


def service_context(principal_dep: Any):
    """Build a ServiceContext for the given Authorized(...) dependency."""

    async def dep(session: SessionDep, container: ContainerDep,
                  principal: Annotated[Principal, Depends(principal_dep)]) -> ServiceContext:
        return ServiceContext(session=session, session_factory=container.session_factory,
                              settings=container.settings, principal=principal, now=utcnow())

    return dep


IdempotencyKey = Annotated[
    str | None,
    Header(alias="Idempotency-Key", description="Required on transactional POSTs; replays return the stored response."),
]
