"""Provider-neutral types shared by the gateway and every provider adapter.

Canonical conversation format (what the harness builds; the adapter translates it per provider):

* ``{"role": "user", "content": str}``
* ``{"role": "assistant", "content": str}`` - a plain text turn (history replayed across runs)
* ``{"role": "assistant", "content": str, "tool_calls": [{"id", "name", "input"}], "provider": str,
  "raw": Any}`` - a model turn inside the current run. ``raw`` is the model's own LangChain
  ``AIMessage`` (Claude thinking blocks, OpenAI reasoning items) and is sent back unchanged to that provider.
* ``{"role": "tool", "results": [{"tool_call_id", "name", "content": str, "is_error": bool}]}``
* ``{"role": "context", "content": str}`` - platform context for this run (authoritative, not from
  the customer). Anthropic: a mid-conversation system message. OpenAI: a developer message.

Tool definitions are canonical too: ``{"name", "description", "input_schema"}`` with a strict
JSON schema (every property required, ``additionalProperties: false``, no ``oneOf``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from app.core.errors import UpstreamUnavailableError

Provider = Literal["anthropic", "openai"]
StopReason = Literal["end_turn", "tool_use", "max_tokens", "refusal"]


@dataclass
class Usage:
    """Token usage. ``input_tokens`` excludes cache reads for every provider (normalized)."""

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
    """One model turn, provider-neutral."""

    text: str
    tool_uses: list[dict[str, Any]]  # [{"id", "name", "input"}]
    stop_reason: str
    raw_content: Any = None  # provider-native output, replayed unchanged within the run
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    provider: str = ""
    request_id: str | None = None


class LLMError(UpstreamUnavailableError):
    code = "LLM_UNAVAILABLE"
    message = "The assistant model is temporarily unavailable."


class ModelNotAvailableError(LLMError):
    """The requested model is not in the catalog, not enabled, or its provider has no key."""

    status_code = 422
    code = "MODEL_NOT_AVAILABLE"
    message = "The selected model is not available."


@dataclass(frozen=True)
class ModelSpec:
    """One catalog entry. Prices are USD per million tokens (for cost reporting only)."""

    id: str
    provider: Provider
    label: str
    context_window: int
    max_output_tokens: int
    input_price: float
    output_price: float
    supports_effort: bool = True

    def cost_usd(self, u: Usage) -> float:
        return round(((u.input_tokens + u.cache_read_tokens) * self.input_price
                      + u.output_tokens * self.output_price) / 1_000_000, 6)


class ProviderAdapter(Protocol):
    provider: Provider

    @property
    def configured(self) -> bool: ...

    @property
    def circuit_state(self) -> str: ...

    async def complete(self, *, spec: ModelSpec, purpose: str, system: str, messages: list[dict[str, Any]],
                       tools: list[dict[str, Any]] | None, max_tokens: int, effort: str,
                       tool_choice_none: bool = False) -> LLMResponse: ...


def tool_result_text(content: Any) -> str:
    return content if isinstance(content, str) else json.dumps(content, default=str, separators=(",", ":"))
