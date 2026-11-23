"""Application error hierarchy + the single error envelope every endpoint returns.

    {"error": {"code": "ORDER_NOT_FOUND", "message": "...", "details": [...], "request_id": "..."}}

Handlers never leak stack traces, SQL, or exception text from unexpected errors.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.context import get_request_id
from app.core.logging import get_logger

log = get_logger(__name__)


class AppError(Exception):
    status_code: int = 500
    code: str = "INTERNAL_ERROR"
    message: str = "An unexpected error occurred."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.message = message or self.message
        self.code = code or self.code
        self.details = details
        self.headers = headers
        super().__init__(self.message)


class BadRequestError(AppError):
    status_code, code, message = 400, "BAD_REQUEST", "The request is invalid."


class AuthenticationError(AppError):
    status_code, code, message = 401, "UNAUTHENTICATED", "Authentication is required."

    def __init__(self, message: str | None = None, **kw: Any) -> None:
        kw.setdefault("headers", {"WWW-Authenticate": "Bearer"})
        super().__init__(message, **kw)


class ForbiddenError(AppError):
    status_code, code, message = 403, "FORBIDDEN", "You do not have access to this resource."


class NotFoundError(AppError):
    status_code, code, message = 404, "NOT_FOUND", "The requested resource was not found."


class ConflictError(AppError):
    status_code, code, message = 409, "CONFLICT", "The request conflicts with the current state."


class BusinessRuleError(AppError):
    """A well-formed request that policy does not allow (e.g. refund outside the window)."""

    status_code, code, message = 422, "BUSINESS_RULE_VIOLATION", "The request violates a business rule."


class RateLimitedError(AppError):
    status_code, code, message = 429, "RATE_LIMITED", "Too many requests. Please slow down."


class UpstreamUnavailableError(AppError):
    status_code, code, message = 503, "UPSTREAM_UNAVAILABLE", "A dependency is temporarily unavailable."


def _envelope(code: str, message: str, details: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message, "request_id": get_request_id()}
    if details is not None:
        body["details"] = details
    return {"error": body}


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        if exc.status_code >= 500:
            log.error("app_error", code=exc.code, error=exc.message)
        return JSONResponse(
            status_code=exc.status_code,
            content=_envelope(exc.code, exc.message, exc.details),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {"loc": list(e.get("loc", ())), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()
        ]
        return JSONResponse(
            status_code=422, content=_envelope("VALIDATION_ERROR", "Request validation failed.", details)
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        message = exc.detail if isinstance(exc.detail, str) else "HTTP error."
        return JSONResponse(status_code=exc.status_code, content=_envelope(code, message))

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled_exception", exc_type=type(exc).__name__)
        return JSONResponse(status_code=500, content=_envelope("INTERNAL_ERROR", AppError.message))
