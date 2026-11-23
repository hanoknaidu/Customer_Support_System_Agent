"""Resilience primitives for external dependencies: circuit breaker + jittered exponential backoff.

The breaker is per-process (each replica protects itself); state is intentionally not shared,
so a flapping dependency is shed independently by every instance.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import TypeVar

from app.core.errors import UpstreamUnavailableError
from app.core.logging import get_logger

log = get_logger(__name__)
T = TypeVar("T")


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitOpenError(UpstreamUnavailableError):
    code = "CIRCUIT_OPEN"
    message = "Dependency temporarily unavailable (circuit open)."


class CircuitBreaker:
    """Classic three-state breaker.

    CLOSED: calls pass; ``failure_threshold`` consecutive failures -> OPEN.
    OPEN: calls fail fast until ``recovery_timeout_s`` has elapsed -> HALF_OPEN.
    HALF_OPEN: one trial call; success -> CLOSED, failure -> OPEN again.
    """

    def __init__(self, name: str, failure_threshold: int = 5, recovery_timeout_s: float = 30.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout_s = recovery_timeout_s
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._trial_in_flight = False

    @property
    def state(self) -> CircuitState:
        if self._state is CircuitState.OPEN and self._clock() - self._opened_at >= self.recovery_timeout_s:
            return CircuitState.HALF_OPEN
        return self._state

    def before_call(self) -> None:
        state = self.state
        if state is CircuitState.OPEN:
            raise CircuitOpenError(details={"dependency": self.name})
        if state is CircuitState.HALF_OPEN:
            if self._trial_in_flight:
                raise CircuitOpenError(details={"dependency": self.name})
            self._trial_in_flight = True

    def record_success(self) -> None:
        if self._state is not CircuitState.CLOSED:
            log.info("circuit_closed", dependency=self.name)
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._trial_in_flight = False

    def record_failure(self) -> None:
        was_half_open = self.state is CircuitState.HALF_OPEN
        self._trial_in_flight = False
        self._failures += 1
        if was_half_open or self._failures >= self.failure_threshold:
            if was_half_open or self._state is CircuitState.CLOSED:
                log.warning("circuit_opened", dependency=self.name, failures=self._failures)
            self._state = CircuitState.OPEN
            self._opened_at = self._clock()

    async def call(self, fn: Callable[[], Awaitable[T]], is_failure: Callable[[BaseException], bool] = lambda e: True) -> T:
        self.before_call()
        try:
            result = await fn()
        except BaseException as exc:
            if is_failure(exc):
                self.record_failure()
            else:
                self._trial_in_flight = False
            raise
        self.record_success()
        return result


def backoff_delay(attempt: int, base_s: float = 0.2, cap_s: float = 3.0) -> float:
    """Full-jitter exponential backoff (AWS architecture blog), attempt starts at 1."""
    return random.uniform(0, min(cap_s, base_s * (2 ** (attempt - 1))))


async def sleep_backoff(attempt: int) -> None:
    await asyncio.sleep(backoff_delay(attempt))
