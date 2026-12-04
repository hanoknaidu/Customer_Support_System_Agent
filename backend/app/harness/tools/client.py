"""HTTP client the agent uses to call the Tool APIs. The agent has no other path to commerce data.

Transport is either the in-process ASGI app (default: same contract, auth, validation, rate limits
and audit as a remote call, without a network hop) or a remote base URL (agent and tool tiers
deployed separately). Callers can't tell the difference.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from app.core.config import Settings
from app.core.context import get_request_id
from app.core.logging import get_logger
from app.core.resilience import CircuitBreaker, CircuitOpenError, sleep_backoff
from app.domain.enums import ToolOutcome

log = get_logger(__name__)
_RETRYABLE_STATUS = {429, 502, 503, 504}


@dataclass
class ToolHttpResult:
    ok: bool
    status: int | None
    data: Any
    error: dict[str, Any] | None
    outcome: ToolOutcome
    latency_ms: int
    attempts: int
    response_bytes: int
    method: str
    route: str


def build_tool_http_client(settings: Settings, app: Any | None) -> tuple[httpx.AsyncClient, bool]:
    timeout = httpx.Timeout(settings.tool_api_timeout_s, connect=2.0)
    limits = httpx.Limits(max_connections=100, max_keepalive_connections=20)
    if settings.tool_api_base_url:
        return httpx.AsyncClient(base_url=settings.tool_api_base_url, timeout=timeout, limits=limits), False
    if app is None:
        raise ValueError("an ASGI app is required when TOOL_API_BASE_URL is not set")
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://tool-api.internal", timeout=timeout), True


class ToolApiClient:
    def __init__(self, http: httpx.AsyncClient, settings: Settings, *, in_process: bool) -> None:
        self._http = http
        self._s = settings
        self._in_process = in_process
        self.breaker = CircuitBreaker("tool-api", settings.tool_circuit_failure_threshold,
                                      settings.tool_circuit_recovery_s)

    async def request(
        self, method: str, route: str, *, path_params: dict[str, Any], token: str, run_id: str,
        query: dict[str, Any] | None = None, json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> ToolHttpResult:
        url = route.format(**{k: quote(str(v), safe="") for k, v in path_params.items()})
        headers = {"Authorization": f"Bearer {token}", "X-Agent-Run-Id": run_id, "Accept": "application/json"}
        if rid := get_request_id():
            headers["X-Request-ID"] = rid
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        params = {k: v for k, v in (query or {}).items() if v is not None}
        retry_safe = method == "GET" or idempotency_key is not None
        max_attempts = 1 + (self._s.tool_api_max_retries if retry_safe else 0)
        start = time.perf_counter()
        attempts = 0
        last_exc: Exception | None = None
        resp: httpx.Response | None = None

        while attempts < max_attempts:
            attempts += 1
            try:
                self.breaker.before_call()
            except CircuitOpenError:
                return self._result(False, None, None, {"code": "CIRCUIT_OPEN", "message": "Tool API unavailable."},
                                    ToolOutcome.CIRCUIT_OPEN, start, attempts, 0, method, route)
            try:
                coro = self._http.request(method, url, params=params, json=json_body, headers=headers)
                # A child task copies the context, so the nested ASGI request can't clobber ours.
                resp = await (asyncio.create_task(coro) if self._in_process else coro)
            except httpx.TimeoutException as exc:
                self.breaker.record_failure()
                last_exc, resp = exc, None
            except httpx.TransportError as exc:
                self.breaker.record_failure()
                last_exc, resp = exc, None
            else:
                if resp.status_code >= 500:
                    self.breaker.record_failure()
                else:
                    self.breaker.record_success()
                if resp.status_code not in _RETRYABLE_STATUS:
                    break
            if attempts < max_attempts:
                await sleep_backoff(attempts)

        if resp is None:
            outcome = ToolOutcome.TIMEOUT if isinstance(last_exc, httpx.TimeoutException) else ToolOutcome.SERVER_ERROR
            log.warning("tool_api_transport_error", route=route, error=type(last_exc).__name__, attempts=attempts)
            return self._result(False, None, None, {"code": outcome.value.upper(), "message": "Tool API did not respond."},
                                outcome, start, attempts, 0, method, route)

        size = len(resp.content)
        try:
            body = resp.json() if resp.content else None
        except ValueError:
            body = None
        if resp.status_code < 400:
            return self._result(True, resp.status_code, body, None, ToolOutcome.SUCCESS, start, attempts, size,
                                method, route)
        err = (body or {}).get("error") if isinstance(body, dict) else None
        err = err or {"code": f"HTTP_{resp.status_code}", "message": "Tool API error."}
        if resp.status_code in (401, 403):
            outcome = ToolOutcome.DENIED
        elif resp.status_code >= 500:
            outcome = ToolOutcome.SERVER_ERROR
        else:
            outcome = ToolOutcome.CLIENT_ERROR
        return self._result(False, resp.status_code, None, err, outcome, start, attempts, size, method, route)

    @staticmethod
    def _result(ok, status, data, error, outcome, start, attempts, size, method, route) -> ToolHttpResult:
        return ToolHttpResult(ok=ok, status=status, data=data, error=error, outcome=outcome,
                              latency_ms=int((time.perf_counter() - start) * 1000), attempts=attempts,
                              response_bytes=size, method=method, route=route)

    async def aclose(self) -> None:
        await self._http.aclose()
