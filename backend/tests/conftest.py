"""Shared fixtures.

* Unit tests need nothing external.
* ``db``-marked tests use PostgreSQL at TEST_DATABASE_URL (default: the docker-compose `support_test` DB).
  The schema is created once per session; every test starts from a fresh load of the 11 `_DB` eval
  fixture orders (`schema.sql` + `seed.sql`), with dates shifted to today.
* The agent runs against :class:`ScriptedLLM`, a deterministic stand-in for the model gateway that
  replays a per-test script of tool calls and answers. Model resolution (catalog, allow-list,
  default) is the real :class:`ModelRouter`; the rest of the stack (graph, guardrails, Tool APIs over
  the in-process transport, Postgres + pgvector) is real.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

import app.models  # noqa: F401
from app.core.config import Settings
from app.core.security import TokenService
from app.db.base import Base
from app.harness.gateway import LLMError, LLMResponse, ModelRouter, ModelSpec, Usage
from app.main import create_app
from scripts.load_data import build_minimal_sqlite, load

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL",
                                   "postgresql+asyncpg://support:support@localhost:5433/support_test")


def make_settings(**overrides: Any) -> Settings:
    base = dict(environment="test", database_url=TEST_DATABASE_URL, kb_path=ROOT / "_KB", log_level="WARNING",
                log_json=False, rate_limit_enabled=False, auth_dev_staff_login=True, db_pool_size=5,
                anthropic_api_key="test-key-not-used", openai_api_key="test-key-not-used",
                kb_embedding_provider="none")
    base.update(overrides)
    return Settings(**base)


# ------------------------------------------------------------------------------ scripted LLM


Step = Callable[[list[dict[str, Any]]], LLMResponse] | LLMResponse | Exception


def tool_call(name: str, _id: str | None = None, **args: Any) -> LLMResponse:
    call_id = _id or f"call_{uuid.uuid4().hex[:12]}"
    return LLMResponse(text="", tool_uses=[{"id": call_id, "name": name, "input": args}], stop_reason="tool_use",
                       usage=Usage(input_tokens=100, output_tokens=20), model="scripted", provider="scripted")


def parallel(*calls: LLMResponse) -> LLMResponse:
    uses = [u for c in calls for u in c.tool_uses]
    return LLMResponse(text="", tool_uses=uses, stop_reason="tool_use", usage=Usage(100, 20), model="scripted",
                       provider="scripted")


def say(text: str) -> LLMResponse:
    return LLMResponse(text=text, tool_uses=[], stop_reason="end_turn",
                       usage=Usage(input_tokens=120, output_tokens=40, cache_read_tokens=80), model="scripted",
                       provider="scripted")


def last_tool_result(messages: list[dict[str, Any]], index: int = 0) -> Any:
    """Parse the JSON of a tool result from the most recent tool message the agent received."""
    tool_msg = next(m for m in reversed(messages) if m["role"] == "tool")
    return json.loads(tool_msg["results"][index]["content"])


SUMMARY_PURPOSES = ("summarize_history", "compact_tools")


class ScriptedLLM(ModelRouter):
    """Gateway double: real catalog resolution, scripted model turns.

    Summarizer calls (compress framework) never consume the script: they are recorded in
    ``summary_calls`` and answered with ``SUMMARY <n>``, or raise when ``summary_error`` is set.
    """

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings, {"anthropic": True, "openai": True})
        self.script: list[Step] = []
        self.calls: list[dict[str, Any]] = []
        self.summary_calls: list[dict[str, Any]] = []
        self.summary_error: Exception | None = None
        self.summary_stop_reason = "end_turn"

    def reset(self, *steps: Step) -> None:
        self.script = list(steps)
        self.calls = []
        self.summary_calls = []
        self.summary_error = None
        self.summary_stop_reason = "end_turn"

    def provider_status(self) -> dict[str, dict[str, Any]]:
        return {p: {"configured": True, "circuit": "closed", "models": [m.id for m in self.models() if m.provider == p]}
                for p in ("anthropic", "openai")}

    async def complete(self, *, model: ModelSpec, purpose: str, system: str, messages: list[dict[str, Any]],
                       tools: list[dict[str, Any]] | None, max_tokens: int, effort: str,
                       tool_choice_none: bool = False) -> LLMResponse:
        if purpose in SUMMARY_PURPOSES:
            self.summary_calls.append({"purpose": purpose, "model": model.id, "system": system, "tools": tools,
                                       "content": messages[0]["content"]})
            if self.summary_error is not None:
                raise self.summary_error
            return LLMResponse(text=f"SUMMARY {len(self.summary_calls)} ({purpose})", tool_uses=[],
                               stop_reason=self.summary_stop_reason, usage=Usage(input_tokens=50, output_tokens=30),
                               model="scripted", provider="scripted")
        self.calls.append({"purpose": purpose, "model": model.id, "system": system, "n_tools": len(tools or []),
                           "messages": json.loads(json.dumps(messages, default=str))})
        if not self.script:
            return say("Is there anything else I can help you with?")
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step):
            return step(messages)
        return step


# ------------------------------------------------------------------------------ fixtures ----


@pytest.fixture(scope="session")
def fixtures_sqlite() -> Path:
    return build_minimal_sqlite()


@pytest.fixture(scope="session")
async def engine() -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(TEST_DATABASE_URL)
    try:
        async with eng.begin() as conn:
            await conn.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
    except OSError as exc:  # pragma: no cover - environment guard
        pytest.skip(f"PostgreSQL not reachable at {TEST_DATABASE_URL}: {exc}")
    yield eng
    await eng.dispose()


@pytest.fixture
async def db(engine: AsyncEngine, fixtures_sqlite: Path) -> AsyncEngine:
    await load(engine, fixtures_sqlite, shift_dates=True, truncate=True, if_empty=False, quiet=True)
    return engine


@pytest.fixture(scope="session")
def settings() -> Settings:
    return make_settings()


@pytest.fixture(scope="session")
def llm(settings: Settings) -> ScriptedLLM:
    return ScriptedLLM(settings)


@pytest.fixture(scope="session")
async def app(settings: Settings, llm: ScriptedLLM, engine: AsyncEngine):
    application = create_app(settings, llm=llm)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app, db) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1",
                                 timeout=30) as c:
        yield c


@pytest.fixture(scope="session")
def tokens(settings: Settings) -> TokenService:
    return TokenService(settings)


@pytest.fixture
def auth(tokens: TokenService):
    """auth.customer(1) / auth.agent(1, 'refunds:write') / auth.staff(3) -> headers."""

    class _Auth:
        @staticmethod
        def customer(cid: int) -> dict[str, str]:
            return {"Authorization": f"Bearer {tokens.issue_customer_token(cid)[0]}"}

        @staticmethod
        def agent(cid: int, *write: str, key: str | None = None) -> dict[str, str]:
            h = {"Authorization": f"Bearer {tokens.issue_agent_token(cid, 'test-run', frozenset(write))}"}
            if key is not None:
                h["Idempotency-Key"] = key
            return h

        @staticmethod
        def staff(sid: int) -> dict[str, str]:
            return {"Authorization": f"Bearer {tokens.issue_staff_token(sid)[0]}"}

    return _Auth()


def new_key() -> str:
    return f"test-{uuid.uuid4().hex}"


async def scalar(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with engine.connect() as conn:
        return (await conn.execute(sa.text(sql), params)).scalar()


__all__ = ["LLMError", "ScriptedLLM", "last_tool_result", "make_settings", "new_key", "parallel", "say", "scalar",
           "tool_call"]
