"""LLM adapter over the official Anthropic SDK (Messages API, beta surface for refusal fallbacks).

Design notes
* **Prompt caching** — the system prompt and the tool list are frozen and deterministic, so they form
  a stable cached prefix (explicit breakpoint on the system block). Top-level ``cache_control``
  additionally caches the growing conversation inside a tool loop. Per-run context is *never* put
  in the system prompt; it arrives as a mid-conversation ``role: "system"`` message.
* **Append-only history** — within a run the assistant ``content`` is appended back unchanged
  (thinking blocks included); across runs only plain text turns are replayed.
* **Resilience** — SDK retries (429/5xx/connection) + a circuit breaker so a provider outage fails
  fast and the agent degrades to a human handoff instead of hanging requests.
* **Refusals** — server-side fallback (``fallbacks="default"``) re-runs a declined request on a
  fallback model inside the same call; a final ``stop_reason == "refusal"`` is handled by the graph.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from app.core.config import Settings
from app.core.errors import UpstreamUnavailableError
from app.core.logging import get_logger
from app.core.metrics import LLM_REQUESTS, LLM_TOKENS
from app.core.resilience import CircuitBreaker, CircuitOpenError

log = get_logger(__name__)
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens


@dataclass
class LLMResponse:
    """Provider-neutral view of one model turn."""

    text: str
    tool_uses: list[dict[str, Any]]  # [{"id", "name", "input"}]
    stop_reason: str
    raw_content: Any  # appended back to the conversation unchanged (SDK blocks or dicts)
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    request_id: str | None = None


class LLMError(UpstreamUnavailableError):
    code = "LLM_UNAVAILABLE"
    message = "The assistant model is temporarily unavailable."


class LLMClient(Protocol):
    async def complete(
        self, *, purpose: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
        max_tokens: int, effort: str, model: str | None = None, json_schema: dict[str, Any] | None = None,
        tool_choice_none: bool = False,
    ) -> LLMResponse: ...

    @property
    def available(self) -> bool: ...

    @property
    def unavailable_reason(self) -> str | None: ...

    @property
    def circuit_state(self) -> str: ...


def credentials_configured(settings: Settings) -> bool:
    """Mirror the SDK's resolution order without contacting the API: key, auth token, CLI profile, WIF."""
    if settings.anthropic_api_key and settings.anthropic_api_key.get_secret_value():
        return True
    env = os.environ
    if env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_PROFILE"):
        return True
    if env.get("ANTHROPIC_FEDERATION_RULE_ID") and (env.get("ANTHROPIC_IDENTITY_TOKEN_FILE") or env.get("ANTHROPIC_IDENTITY_TOKEN")):
        return True
    return (Path.home() / ".config" / "anthropic").is_dir()


class AnthropicLLM:
    def __init__(self, settings: Settings) -> None:
        import anthropic  # local import keeps the SDK optional for unit tests

        self._anthropic = anthropic
        self._s = settings
        key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
        # No key -> the SDK resolves ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN / an `ant auth login` profile.
        self._client = anthropic.AsyncAnthropic(
            api_key=key, timeout=settings.llm_timeout_s, max_retries=settings.llm_max_retries)
        self._breaker = CircuitBreaker("anthropic", settings.llm_circuit_failure_threshold,
                                       settings.llm_circuit_recovery_s)
        self._configured = credentials_configured(settings)
        if not self._configured:
            log.warning("llm_credentials_missing", hint="set ANTHROPIC_API_KEY or run `ant auth login`")

    @property
    def available(self) -> bool:
        return self._configured

    @property
    def unavailable_reason(self) -> str | None:
        return None if self._configured else "no Anthropic credentials configured (set ANTHROPIC_API_KEY)"

    @property
    def circuit_state(self) -> str:
        return self._breaker.state.value

    def _is_failure(self, exc: BaseException) -> bool:
        a = self._anthropic
        if isinstance(exc, a.APIStatusError):
            return exc.status_code == 429 or exc.status_code >= 500
        return isinstance(exc, a.APIConnectionError | a.APITimeoutError)

    async def complete(
        self, *, purpose: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
        max_tokens: int, effort: str, model: str | None = None, json_schema: dict[str, Any] | None = None,
        tool_choice_none: bool = False,
    ) -> LLMResponse:
        model = model or self._s.llm_model
        output_config: dict[str, Any] = {"effort": effort}
        if json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": messages,
            "output_config": output_config,
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            kwargs["tools"] = tools
            if tool_choice_none:
                kwargs["tool_choice"] = {"type": "none"}
        if self._s.llm_refusal_fallback:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"

        async def call():
            return await self._client.beta.messages.create(**kwargs)

        a = self._anthropic
        try:
            resp = await self._breaker.call(call, is_failure=self._is_failure)
        except CircuitOpenError:
            LLM_REQUESTS.labels(model, purpose, "circuit_open").inc()
            raise LLMError("The assistant model is temporarily unavailable (circuit open).",
                           code="LLM_CIRCUIT_OPEN") from None
        except a.RateLimitError as exc:
            LLM_REQUESTS.labels(model, purpose, "rate_limited").inc()
            raise LLMError("The assistant model is rate limited.", code="LLM_RATE_LIMITED") from exc
        except a.APITimeoutError as exc:
            LLM_REQUESTS.labels(model, purpose, "timeout").inc()
            raise LLMError("The assistant model timed out.", code="LLM_TIMEOUT") from exc
        except a.APIConnectionError as exc:
            LLM_REQUESTS.labels(model, purpose, "connection_error").inc()
            raise LLMError("Could not reach the assistant model.", code="LLM_CONNECTION_ERROR") from exc
        except a.AuthenticationError as exc:
            LLM_REQUESTS.labels(model, purpose, "auth_error").inc()
            log.error("llm_auth_error")
            raise LLMError("The assistant model is misconfigured.", code="LLM_AUTH_ERROR") from exc
        except a.BadRequestError as exc:
            LLM_REQUESTS.labels(model, purpose, "bad_request").inc()
            log.error("llm_bad_request", error=str(exc)[:500])
            raise LLMError("The assistant model rejected the request.", code="LLM_BAD_REQUEST") from exc
        except a.APIStatusError as exc:
            LLM_REQUESTS.labels(model, purpose, f"http_{exc.status_code}").inc()
            raise LLMError("The assistant model returned an error.", code="LLM_UPSTREAM_ERROR") from exc
        except TypeError as exc:  # raised client-side by the SDK when no credentials resolve
            if "authentication" not in str(exc).lower():
                raise
            LLM_REQUESTS.labels(model, purpose, "not_configured").inc()
            raise LLMError("The assistant model is not configured.", code="LLM_NOT_CONFIGURED") from exc

        text = "".join(b.text for b in resp.content if b.type == "text")
        tool_uses = [{"id": b.id, "name": b.name, "input": b.input} for b in resp.content if b.type == "tool_use"]
        u = resp.usage
        usage = Usage(input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
                      cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
                      cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0)
        LLM_REQUESTS.labels(model, purpose, "success").inc()
        for kind, n in (("input", usage.input_tokens), ("output", usage.output_tokens),
                        ("cache_read", usage.cache_read_tokens), ("cache_write", usage.cache_write_tokens)):
            LLM_TOKENS.labels(model, kind).inc(n)
        return LLMResponse(text=text, tool_uses=tool_uses, stop_reason=resp.stop_reason or "end_turn",
                           raw_content=resp.content, usage=usage, model=resp.model or model,
                           request_id=getattr(resp, "_request_id", None))


class DisabledLLM:
    """Used when LLM_PROVIDER=disabled: the agent API reports itself unavailable."""

    available = False
    unavailable_reason = "LLM_PROVIDER=disabled"
    circuit_state = "disabled"

    async def complete(self, **_: Any) -> LLMResponse:
        raise LLMError("The assistant is disabled in this environment.", code="LLM_DISABLED")


def build_llm(settings: Settings) -> LLMClient:
    if settings.llm_provider == "disabled":
        return DisabledLLM()
    return AnthropicLLM(settings)


def parse_json_text(text: str) -> dict[str, Any]:
    """Structured-output responses are guaranteed JSON text; be tolerant of stray whitespace."""
    return json.loads(text.strip())
