"""OpenAI adapter (official SDK, Responses API).

* ``store=False``: OpenAI keeps no conversation state. Encrypted reasoning items are requested
  (``include=["reasoning.encrypted_content"]``) and sent back unchanged within a run, which is
  OpenAI's equivalent of replaying Claude's thinking blocks.
* Run context becomes a ``developer`` message; tool results become ``function_call_output`` items.
* Prompt caching is automatic on OpenAI for a stable prefix (instructions + tools), which the
  harness keeps byte-stable. ``prompt_cache_key`` groups requests that share it.
* ``usage.input_tokens`` from OpenAI *includes* cached tokens; it is normalized so ``Usage``
  means the same thing for every provider.
"""

from __future__ import annotations

import json
import os
from typing import Any

from app.agent.llm._calls import guarded_call
from app.agent.llm.base import LLMResponse, ModelSpec, Usage
from app.core.config import Settings
from app.core.metrics import LLM_TOKENS
from app.core.resilience import CircuitBreaker

_EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "xhigh"}


def to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": "function", "name": t["name"], "description": t["description"], "parameters": t["input_schema"],
             "strict": True} for t in tools]


def _dump(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return item
    return item.model_dump(mode="json", exclude_none=True)


def to_openai_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "context":
            out.append({"role": "developer", "content": m["content"]})
        elif role == "tool":
            out += [{"type": "function_call_output", "call_id": r["tool_call_id"], "output": r["content"]}
                    for r in m["results"]]
        elif role == "assistant" and m.get("tool_calls") is not None:
            if m.get("provider") == "openai" and m.get("raw") is not None:
                out += [_dump(i) for i in m["raw"]]
            else:
                if m.get("content"):
                    out.append({"role": "assistant", "content": m["content"]})
                out += [{"type": "function_call", "call_id": c["id"], "name": c["name"],
                         "arguments": json.dumps(c["input"])} for c in m["tool_calls"]]
        else:
            out.append({"role": role, "content": m["content"]})
    return out


def parse_output(resp: Any) -> tuple[str, list[dict[str, Any]], str]:
    texts: list[str] = []
    calls: list[dict[str, Any]] = []
    refused = False
    for item in resp.output or []:
        if item.type == "message":
            for part in item.content or []:
                if part.type == "output_text":
                    texts.append(part.text)
                elif part.type == "refusal":
                    refused = True
        elif item.type == "function_call":
            try:
                args = json.loads(item.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_unparseable_arguments": item.arguments}
            calls.append({"id": item.call_id, "name": item.name, "input": args})
    incomplete = getattr(getattr(resp, "incomplete_details", None), "reason", None)
    if calls:
        stop = "tool_use"
    elif refused or incomplete == "content_filter":
        stop = "refusal"
    elif incomplete == "max_output_tokens":
        stop = "max_tokens"
    else:
        stop = "end_turn"
    return "".join(texts), calls, stop


class OpenAIAdapter:
    provider = "openai"

    def __init__(self, settings: Settings) -> None:
        import openai

        self._sdk = openai
        self._s = settings
        key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        self._configured = bool(key or os.environ.get("OPENAI_API_KEY"))
        # The SDK raises at construction when no key resolves; build lazily so a missing OpenAI key
        # only hides OpenAI models instead of breaking startup.
        self._client = (openai.AsyncOpenAI(api_key=key, timeout=settings.llm_timeout_s,
                                           max_retries=settings.llm_max_retries) if self._configured else None)
        self._breaker = CircuitBreaker("openai", settings.llm_circuit_failure_threshold,
                                       settings.llm_circuit_recovery_s)

    @property
    def configured(self) -> bool:
        return self._configured

    @property
    def circuit_state(self) -> str:
        return self._breaker.state.value

    async def complete(self, *, spec: ModelSpec, purpose: str, system: str, messages: list[dict[str, Any]],
                       tools: list[dict[str, Any]] | None, max_tokens: int, effort: str,
                       tool_choice_none: bool = False) -> LLMResponse:
        if self._client is None:
            raise TypeError("OpenAI api_key is not configured")
        kwargs: dict[str, Any] = {
            "model": spec.id,
            "instructions": system,
            "input": to_openai_input(messages),
            "max_output_tokens": min(max_tokens, spec.max_output_tokens),
            "store": False,
            "include": ["reasoning.encrypted_content"],
            "prompt_cache_key": "support-agent-v1",
        }
        if spec.supports_effort:
            kwargs["reasoning"] = {"effort": _EFFORT.get(effort, "medium")}
        if tools:
            kwargs["tools"] = to_openai_tools(tools)
            kwargs["parallel_tool_calls"] = True
            if tool_choice_none:
                kwargs["tool_choice"] = "none"

        resp = await guarded_call(self._sdk, self._breaker, provider=self.provider, model=spec.id, purpose=purpose,
                                  call=lambda: self._client.responses.create(**kwargs))
        text, calls, stop = parse_output(resp)
        u = resp.usage
        cached = (getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0) if u else 0
        usage = Usage(input_tokens=max(0, (u.input_tokens or 0) - cached) if u else 0,
                      output_tokens=(u.output_tokens or 0) if u else 0, cache_read_tokens=cached)
        for kind, n in (("input", usage.input_tokens), ("output", usage.output_tokens),
                        ("cache_read", usage.cache_read_tokens)):
            LLM_TOKENS.labels(spec.id, kind).inc(n)
        return LLMResponse(text=text, tool_uses=calls, stop_reason=stop, raw_content=list(resp.output or []),
                           usage=usage, model=resp.model or spec.id, provider=self.provider,
                           request_id=getattr(resp, "_request_id", None))
