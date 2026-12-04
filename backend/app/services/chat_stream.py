"""Server-Sent Events for one chat turn (POST /agent/chat/stream).

The stream wraps :meth:`AgentService.chat` without changing it. Events, in order:

    event: accepted   StreamAccepted      sent at once: the turn passed validation, the run is starting
    : keep-alive                           SSE comment every ``keepalive_s`` while the agent works
    event: message    StreamMessage       the reply (ChatResponse + stored message ids)
    event: done       {"run_id": ...}     end of the turn
  or
    event: error      StreamError         the turn failed after the stream opened; no message follows

Token-level ``delta`` events are reserved for the agent phase; clients must ignore unknown events.
If the client disconnects (the customer pressed Stop), the run is cancelled so the conversation is
free for the next message straight away instead of staying busy until the run finishes.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.context import get_request_id
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AgentRun
from app.schemas.agent import ChatResponse, StreamAccepted, StreamError, StreamMessage

log = get_logger(__name__)

SSE_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Connection": "keep-alive"}

# Cancelled runs finish their cleanup (marking the run failed, freeing the session) in the background.
_cleanup: set[asyncio.Task] = set()


def sse(event: str, data: BaseModel | dict[str, Any]) -> str:
    payload = data.model_dump_json() if isinstance(data, BaseModel) else json.dumps(data, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


async def _message_ids(sf: async_sessionmaker[AsyncSession], resp: ChatResponse) -> StreamMessage:
    async with sf() as s:
        run = await s.get(AgentRun, resp.run_id)
    return StreamMessage(**resp.model_dump(), message_id=run.assistant_message_id if run else None,
                         user_message_id=run.user_message_id if run else None)


async def stream_turn(run: Callable[[], Awaitable[ChatResponse]], *, accepted: StreamAccepted,
                      session_factory: async_sessionmaker[AsyncSession],
                      keepalive_s: float = 15.0) -> AsyncIterator[str]:
    yield sse("accepted", accepted)
    task = asyncio.ensure_future(run())
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=keepalive_s)
            if not done:
                yield ": keep-alive\n\n"
        try:
            resp = task.result()
        except AppError as exc:
            yield sse("error", StreamError(status=exc.status_code, code=exc.code, message=exc.message,
                                           request_id=get_request_id()))
            return
        except Exception as exc:  # noqa: BLE001 - never leak internals into the stream
            log.exception("chat_stream_failed", exc_type=type(exc).__name__)
            yield sse("error", StreamError(status=500, code="INTERNAL_ERROR", message=AppError.message,
                                           request_id=get_request_id()))
            return
        yield sse("message", await _message_ids(session_factory, resp))
        yield sse("done", {"run_id": str(resp.run_id), "session_id": resp.session_id})
    finally:
        if not task.done():
            log.info("chat_stream_client_disconnected")
            task.cancel()
            _cleanup.add(task)
            task.add_done_callback(_cleanup.discard)
