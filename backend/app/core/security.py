"""Authentication & authorization primitives.

Three kinds of principal share one JWT format:

* ``customer`` — an end customer. Their token may only talk to the **Agentic APIs**
  (``agent:chat`` / ``agent:read``). The frontend never calls Tool APIs directly.
* ``agent``    — a short-lived token the orchestration layer mints *per run*, delegated from
  the authenticated customer (``cid``) with an RFC 8693-style ``act`` claim. Read scopes by
  default; a write scope is added only on the code path that executes an action the customer
  explicitly confirmed. Tool APIs enforce ownership against ``cid`` exactly as for a customer.
* ``staff``    — human support staff (approvals, observability, read access to any customer).
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import StrEnum

import jwt

from app.core.config import Settings
from app.core.errors import AuthenticationError, ForbiddenError


class Role(StrEnum):
    CUSTOMER = "customer"
    AGENT = "agent"
    STAFF = "staff"


class Scope(StrEnum):
    AGENT_CHAT = "agent:chat"
    AGENT_READ = "agent:read"
    AGENT_ADMIN = "agent:admin"
    CUSTOMERS_READ = "customers:read"
    ORDERS_READ = "orders:read"
    PRODUCTS_READ = "products:read"
    KB_READ = "kb:read"
    TICKETS_READ = "tickets:read"
    TICKETS_WRITE = "tickets:write"
    REFUNDS_WRITE = "refunds:write"
    RETURNS_WRITE = "returns:write"
    ORDERS_CANCEL = "orders:cancel"
    CREDITS_WRITE = "credits:write"
    APPROVALS_READ = "approvals:read"
    APPROVALS_DECIDE = "approvals:decide"


CUSTOMER_SCOPES = frozenset({Scope.AGENT_CHAT, Scope.AGENT_READ})
AGENT_READ_SCOPES = frozenset(
    {
        Scope.CUSTOMERS_READ,
        Scope.ORDERS_READ,
        Scope.PRODUCTS_READ,
        Scope.KB_READ,
        Scope.TICKETS_READ,
        Scope.TICKETS_WRITE,  # opening a ticket / escalation is not a money movement
    }
)
WRITE_SCOPES = frozenset({Scope.REFUNDS_WRITE, Scope.RETURNS_WRITE, Scope.ORDERS_CANCEL, Scope.CREDITS_WRITE})
STAFF_SCOPES = frozenset(set(Scope) - {Scope.AGENT_CHAT})


@dataclass(frozen=True)
class Principal:
    subject: str
    role: Role
    scopes: frozenset[str]
    token_id: str
    customer_id: int | None = None
    staff_id: int | None = None
    run_id: str | None = None
    extra: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def is_staff(self) -> bool:
        return self.role is Role.STAFF

    @property
    def is_agent(self) -> bool:
        return self.role is Role.AGENT

    @property
    def actor_type(self) -> str:
        return self.role.value

    @property
    def rate_limit_key(self) -> str:
        return self.subject

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    def require_scope(self, *scopes: str) -> None:
        missing = [s for s in scopes if s not in self.scopes]
        if missing:
            raise ForbiddenError("Token is missing a required scope.", code="INSUFFICIENT_SCOPE",
                                 details={"required": missing})

    def can_access_customer(self, customer_id: int) -> bool:
        return self.is_staff or (self.customer_id is not None and self.customer_id == customer_id)


class TokenService:
    def __init__(self, settings: Settings) -> None:
        self._s = settings
        self._key = settings.jwt_secret.get_secret_value()

    # ---- minting --------------------------------------------------------------------------
    def _encode(self, claims: dict, ttl_s: int) -> tuple[str, int]:
        now = int(time.time())
        payload = {
            "iss": self._s.jwt_issuer,
            "aud": self._s.jwt_audience,
            "iat": now,
            "nbf": now,
            "exp": now + ttl_s,
            "jti": uuid.uuid4().hex,
            **claims,
        }
        return jwt.encode(payload, self._key, algorithm=self._s.jwt_algorithm), ttl_s

    def issue_customer_token(self, customer_id: int) -> tuple[str, int]:
        return self._encode(
            {"sub": f"customer:{customer_id}", "role": Role.CUSTOMER, "cid": customer_id,
             "scope": " ".join(sorted(CUSTOMER_SCOPES))},
            self._s.customer_token_ttl_s,
        )

    def issue_staff_token(self, staff_id: int, scopes: frozenset[str] = STAFF_SCOPES) -> tuple[str, int]:
        return self._encode(
            {"sub": f"staff:{staff_id}", "role": Role.STAFF, "sid": staff_id, "scope": " ".join(sorted(scopes))},
            self._s.staff_token_ttl_s,
        )

    def issue_agent_token(self, customer_id: int, run_id: str, extra_scopes: frozenset[str] = frozenset()) -> str:
        unknown = extra_scopes - WRITE_SCOPES
        if unknown:
            raise ValueError(f"agent tokens may only add write scopes, got {sorted(unknown)}")
        token, _ = self._encode(
            {
                "sub": f"agent:{customer_id}",
                "role": Role.AGENT,
                "cid": customer_id,
                "act": {"sub": "support-agent", "run_id": run_id},
                "scope": " ".join(sorted(AGENT_READ_SCOPES | extra_scopes)),
            },
            self._s.agent_delegation_ttl_s,
        )
        return token

    # ---- verification -------------------------------------------------------------------
    def decode(self, token: str) -> Principal:
        try:
            claims = jwt.decode(
                token,
                self._key,
                algorithms=[self._s.jwt_algorithm],
                audience=self._s.jwt_audience,
                issuer=self._s.jwt_issuer,
                options={"require": ["exp", "iat", "sub", "jti", "aud", "iss"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError("Token has expired.", code="TOKEN_EXPIRED") from exc
        except jwt.PyJWTError as exc:
            raise AuthenticationError("Token is invalid.", code="TOKEN_INVALID") from exc

        try:
            role = Role(claims.get("role"))
        except ValueError as exc:
            raise AuthenticationError("Token is invalid.", code="TOKEN_INVALID") from exc
        if role in (Role.CUSTOMER, Role.AGENT) and not isinstance(claims.get("cid"), int):
            raise AuthenticationError("Token is invalid.", code="TOKEN_INVALID")
        if role is Role.STAFF and not isinstance(claims.get("sid"), int):
            raise AuthenticationError("Token is invalid.", code="TOKEN_INVALID")

        return Principal(
            subject=claims["sub"],
            role=role,
            scopes=frozenset(claims.get("scope", "").split()),
            token_id=claims["jti"],
            customer_id=claims.get("cid"),
            staff_id=claims.get("sid"),
            run_id=(claims.get("act") or {}).get("run_id"),
        )
