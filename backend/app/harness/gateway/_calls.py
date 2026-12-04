"""Shared call wrapper: circuit breaker + mapping of SDK exceptions to typed :class:`LLMError` codes.

The Anthropic and OpenAI SDKs expose the same exception names, so one mapping serves both. LangChain
re-raises SDK exceptions (its own error classes subclass them), so the mapping still applies.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from app.core.logging import get_logger
from app.core.metrics import LLM_REQUESTS
from app.core.resilience import CircuitBreaker, CircuitOpenError
from app.harness.gateway.base import LLMError

log = get_logger(__name__)
T = TypeVar("T")


def is_transient(sdk: Any, exc: BaseException) -> bool:
    if isinstance(exc, sdk.APIStatusError):
        return exc.status_code == 429 or exc.status_code >= 500
    return isinstance(exc, sdk.APIConnectionError | sdk.APITimeoutError)


async def guarded_call(sdk: Any, breaker: CircuitBreaker, *, provider: str, model: str, purpose: str,
                       call: Callable[[], Awaitable[T]]) -> T:
    def fail(label: str, message: str, code: str) -> LLMError:
        LLM_REQUESTS.labels(model, purpose, label).inc()
        return LLMError(message, code=code, details={"provider": provider, "model": model})

    try:
        result = await breaker.call(call, is_failure=lambda e: is_transient(sdk, e))
    except CircuitOpenError:
        raise fail("circuit_open", "The selected model is temporarily unavailable (circuit open).",
                   "LLM_CIRCUIT_OPEN") from None
    except sdk.RateLimitError as exc:
        raise fail("rate_limited", "The selected model is rate limited.", "LLM_RATE_LIMITED") from exc
    except sdk.APITimeoutError as exc:
        raise fail("timeout", "The selected model timed out.", "LLM_TIMEOUT") from exc
    except sdk.APIConnectionError as exc:
        raise fail("connection_error", "Could not reach the selected model.", "LLM_CONNECTION_ERROR") from exc
    except sdk.AuthenticationError as exc:
        log.error("llm_auth_error", provider=provider)
        raise fail("auth_error", "The selected model is misconfigured.", "LLM_AUTH_ERROR") from exc
    except sdk.BadRequestError as exc:
        log.error("llm_bad_request", provider=provider, model=model, error=str(exc)[:500])
        raise fail("bad_request", "The selected model rejected the request.", "LLM_BAD_REQUEST") from exc
    except sdk.APIStatusError as exc:
        raise fail(f"http_{exc.status_code}", "The selected model returned an error.", "LLM_UPSTREAM_ERROR") from exc
    except TypeError as exc:  # raised client-side by the SDKs when no credentials resolve
        if "api_key" not in str(exc).lower() and "authentication" not in str(exc).lower():
            raise
        raise fail("not_configured", "The selected model is not configured.", "LLM_NOT_CONFIGURED") from exc
    LLM_REQUESTS.labels(model, purpose, "success").inc()
    return result
