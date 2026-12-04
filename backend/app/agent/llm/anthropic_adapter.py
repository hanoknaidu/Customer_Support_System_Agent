"""Anthropic adapter (official SDK, Messages API).

* **Prompt caching** - the system prompt and tool list are frozen and byte-stable, so they form a
  cached prefix (explicit breakpoint on the system block); top-level ``cache_control`` also caches
  the growing conversation inside the loop. Run context arrives as a mid-conversation
  ``role: "system"`` message, so it never invalidates the prefix.
* **Reasoning state** - within a run the assistant ``content`` (thinking blocks included) is sent
  back unchanged; across runs only plain text turns are replayed.
* **No model switching** - the server-side refusal fallback (which retries on another model) is
  only sent when ``LLM_REFUSAL_FALLBACK=true``; the default is off.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from app.agent.llm._calls import guarded_call
from app.agent.llm.base import LLMResponse, ModelSpec, Usage
from app.core.config import Settings
from app.core.logging import get_logger
from app.core.metrics import LLM_TOKENS
from app.core.resilience import CircuitBreaker

log = get_logger(__name__)
FALLBACK_BETA = "server-side-fallback-2026-07-01"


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


def to_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"name": t["name"], "description": t["description"], "input_schema": t["input_schema"], "strict": True}
            for t in tools]


def to_anthropic_messages(messages: list[dict[str, Any]], *, system_messages: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "context":
            if system_messages:
                out.append({"role": "system", "content": m["content"]})
            else:  # attach to the latest user turn as a tagged block
                block = {"type": "text", "text": f"<platform_context>\n{m['content']}\n</platform_context>"}
                if out and out[-1]["role"] == "user":
                    prev = out[-1]["content"]
                    out[-1] = {"role": "user", "content": ([{"type": "text", "text": prev}] if isinstance(prev, str)
                                                           else list(prev)) + [block]}
                else:
                    out.append({"role": "user", "content": [block]})
        elif role == "tool":
            out.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": r["tool_call_id"], "content": r["content"],
                 **({"is_error": True} if r.get("is_error") else {})} for r in m["results"]]})
        elif role == "assistant" and m.get("tool_calls") is not None:
            if m.get("provider") == "anthropic" and m.get("raw") is not None:
                out.append({"role": "assistant", "content": m["raw"]})
            else:  # produced elsewhere (tests / another provider): rebuild plain blocks
                blocks: list[dict[str, Any]] = [{"type": "text", "text": m["content"]}] if m.get("content") else []
                blocks += [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["input"]}
                           for c in m["tool_calls"]]
                out.append({"role": "assistant", "content": blocks})
        else:
            out.append({"role": role, "content": m["content"]})
    return out


class AnthropicAdapter:
    provider = "anthropic"

    def __init__(self, settings: Settings) -> None:
        import anthropic  # local import keeps the SDK optional for unit tests

        self._sdk = anthropic
        self._s = settings
        key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
        # No key -> the SDK resolves ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN / an `ant auth login` profile.
        self._client = anthropic.AsyncAnthropic(api_key=key, timeout=settings.llm_timeout_s,
                                                max_retries=settings.llm_max_retries)
        self._breaker = CircuitBreaker("anthropic", settings.llm_circuit_failure_threshold,
                                       settings.llm_circuit_recovery_s)
        self._configured = credentials_configured(settings)

    @property
    def configured(self) -> bool:
        return self._configured

    @property
    def circuit_state(self) -> str:
        return self._breaker.state.value

    async def complete(self, *, spec: ModelSpec, purpose: str, system: str, messages: list[dict[str, Any]],
                       tools: list[dict[str, Any]] | None, max_tokens: int, effort: str,
                       tool_choice_none: bool = False) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": spec.id,
            "max_tokens": min(max_tokens, spec.max_output_tokens),
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": to_anthropic_messages(messages, system_messages=self._s.llm_system_messages),
            "cache_control": {"type": "ephemeral"},
        }
        if spec.supports_effort:
            kwargs["output_config"] = {"effort": effort}
        if tools:
            kwargs["tools"] = to_anthropic_tools(tools)
            if tool_choice_none:
                kwargs["tool_choice"] = {"type": "none"}
        if self._s.llm_refusal_fallback:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        create = self._client.beta.messages.create  # beta surface: output_config + top-level cache_control

        resp = await guarded_call(self._sdk, self._breaker, provider=self.provider, model=spec.id, purpose=purpose,
                                  call=lambda: create(**kwargs))
        text = "".join(b.text for b in resp.content if b.type == "text")
        tool_uses = [{"id": b.id, "name": b.name, "input": b.input} for b in resp.content if b.type == "tool_use"]
        u = resp.usage
        usage = Usage(input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
                      cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
                      cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0)
        for kind, n in (("input", usage.input_tokens), ("output", usage.output_tokens),
                        ("cache_read", usage.cache_read_tokens), ("cache_write", usage.cache_write_tokens)):
            LLM_TOKENS.labels(spec.id, kind).inc(n)
        return LLMResponse(text=text, tool_uses=tool_uses, stop_reason=resp.stop_reason or "end_turn",
                           raw_content=resp.content, usage=usage, model=resp.model or spec.id, provider=self.provider,
                           request_id=getattr(resp, "_request_id", None))
