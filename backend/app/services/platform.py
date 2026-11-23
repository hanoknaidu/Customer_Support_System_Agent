"""Cross-cutting services: request context, audit logging and idempotency."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.context import get_request_id
from app.core.errors import BadRequestError, BusinessRuleError, ConflictError
from app.core.logging import get_logger
from app.core.redaction import redact
from app.core.security import Principal
from app.domain import enums as E
from app.domain.policies import PolicyConfig
from app.models import AuditLog
from app.repositories.support import AuditRepository, IdempotencyRepository

log = get_logger(__name__)
_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class ServiceContext:
    """Everything a service needs for one request. Built by the API dependency layer."""

    session: AsyncSession
    session_factory: async_sessionmaker[AsyncSession]
    settings: Settings
    principal: Principal
    now: datetime

    @property
    def policy(self) -> PolicyConfig:
        return PolicyConfig(refund_window_days=self.settings.refund_window_days,
                            agent_approval_limit_cents=self.settings.agent_approval_limit_cents,
                            holiday_extension_enabled=self.settings.holiday_return_extension)


class AuditService:
    def __init__(self, ctx: ServiceContext) -> None:
        self._ctx = ctx

    def _entry(self, action: str, resource_type: str, resource_id: str | None, outcome: E.AuditOutcome,
               customer_id: int | None, details: dict[str, Any] | None) -> AuditLog:
        p = self._ctx.principal
        return AuditLog(
            actor_type=p.actor_type, actor_id=p.subject, customer_id=customer_id, agent_run_id=p.run_id,
            action=action, resource_type=resource_type, resource_id=resource_id, outcome=outcome,
            request_id=get_request_id(), details=redact(details or {}),
        )

    def record(self, action: str, resource_type: str, resource_id: str | None, *, customer_id: int | None,
               details: dict[str, Any] | None = None, outcome: E.AuditOutcome = E.AuditOutcome.SUCCESS) -> None:
        """Audit inside the current transaction (atomic with the business write)."""
        AuditRepository(self._ctx.session).add(
            self._entry(action, resource_type, resource_id, outcome, customer_id, details))
        log.info("audit", action=action, resource_type=resource_type, resource_id=resource_id, outcome=outcome)

    async def record_independent(self, action: str, resource_type: str, resource_id: str | None, *,
                                 customer_id: int | None, outcome: E.AuditOutcome,
                                 details: dict[str, Any] | None = None) -> None:
        """Audit in its own transaction, so denied/failed attempts survive the request rollback."""
        try:
            async with self._ctx.session_factory() as s, s.begin():
                AuditRepository(s).add(self._entry(action, resource_type, resource_id, outcome, customer_id, details))
        except Exception:  # noqa: BLE001 - auditing must never mask the original error
            log.exception("audit_write_failed", action=action)


class IdempotencyService:
    """Exactly-once semantics for transactional POSTs keyed by the ``Idempotency-Key`` header."""

    def __init__(self, ctx: ServiceContext) -> None:
        self._ctx = ctx
        self._repo = IdempotencyRepository(ctx.session)

    @staticmethod
    def request_hash(operation: str, payload: dict[str, Any]) -> str:
        canonical = json.dumps({"op": operation, "payload": payload}, sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()

    async def execute(
        self, key: str | None, operation: str, payload: dict[str, Any],
        fn: Callable[[], Awaitable[tuple[int, dict[str, Any]]]],
    ) -> tuple[int, dict[str, Any], bool]:
        """Returns (status_code, body, replayed)."""
        if not key:
            raise BadRequestError("An Idempotency-Key header is required for this operation.",
                                  code="IDEMPOTENCY_KEY_REQUIRED")
        if not _IDEMPOTENCY_KEY.match(key):
            raise BadRequestError("Idempotency-Key must be 8-128 characters of [A-Za-z0-9_.:-].",
                                  code="IDEMPOTENCY_KEY_INVALID")
        scope = self._ctx.principal.subject
        digest = self.request_hash(operation, payload)

        async def replay_or_none() -> tuple[int, dict[str, Any], bool] | None:
            existing = await self._repo.get(scope, key, self._ctx.now)
            if existing is None:
                return None
            if existing.request_hash != digest:
                raise BusinessRuleError("This Idempotency-Key was already used with a different request.",
                                        code="IDEMPOTENCY_KEY_REUSED")
            if existing.response_status == 0:
                raise ConflictError("A request with this Idempotency-Key is still in progress.",
                                    code="IDEMPOTENCY_IN_PROGRESS")
            return existing.response_status, existing.response_body, True

        if (hit := await replay_or_none()) is not None:
            return hit
        expires = self._ctx.now + timedelta(hours=self._ctx.settings.idempotency_ttl_hours)
        if not await self._repo.claim(scope=scope, key=key, operation=operation, request_hash=digest,
                                      expires_at=expires):
            if (hit := await replay_or_none()) is not None:
                return hit
            raise ConflictError("A request with this Idempotency-Key is still in progress.",
                                code="IDEMPOTENCY_IN_PROGRESS")
        status, body = await fn()
        await self._repo.complete(scope=scope, key=key, status=status, body=body)
        return status, body, False
