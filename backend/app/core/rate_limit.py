"""Fixed-window rate limiting with a Redis backend (shared across replicas) or an in-memory
fallback (single process / tests).

If Redis is unreachable the limiter **fails open** and logs: rate limiting is abuse protection,
not a correctness control, and must not take the support API down with it.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Protocol

from app.core.logging import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    reset_after_s: int


class RateLimiter(Protocol):
    async def hit(self, key: str, limit: int, window_s: int) -> RateLimitResult: ...

    async def close(self) -> None: ...


class InMemoryRateLimiter:
    def __init__(self) -> None:
        self._counts: dict[tuple[str, int], int] = {}
        self._lock = asyncio.Lock()

    async def hit(self, key: str, limit: int, window_s: int) -> RateLimitResult:
        now = time.time()
        window = int(now // window_s)
        async with self._lock:
            if len(self._counts) > 50_000:  # drop stale windows
                self._counts = {k: v for k, v in self._counts.items() if k[1] >= window}
            count = self._counts.get((key, window), 0) + 1
            self._counts[(key, window)] = count
        reset = int(window_s - (now % window_s)) or 1
        return RateLimitResult(count <= limit, limit, max(0, limit - count), reset)

    async def close(self) -> None:
        return None


class RedisRateLimiter:
    def __init__(self, url: str) -> None:
        import redis.asyncio as redis  # imported lazily: optional dependency at runtime

        self._redis = redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)

    async def hit(self, key: str, limit: int, window_s: int) -> RateLimitResult:
        now = time.time()
        window = int(now // window_s)
        rkey = f"rl:{key}:{window}"
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.incr(rkey)
                pipe.expire(rkey, window_s + 1, nx=True)
                count, _ = await pipe.execute()
        except Exception as exc:  # noqa: BLE001 - fail open on any Redis failure
            log.warning("rate_limiter_unavailable", error=type(exc).__name__)
            return RateLimitResult(True, limit, limit, window_s)
        reset = int(window_s - (now % window_s)) or 1
        return RateLimitResult(int(count) <= limit, limit, max(0, limit - int(count)), reset)

    async def ping(self) -> bool:
        try:
            return bool(await self._redis.ping())
        except Exception:  # noqa: BLE001
            return False

    async def close(self) -> None:
        await self._redis.aclose()


def build_rate_limiter(redis_url: str | None) -> RateLimiter:
    return RedisRateLimiter(redis_url) if redis_url else InMemoryRateLimiter()
