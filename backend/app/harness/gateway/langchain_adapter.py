"""One provider adapter for every model, built on LangChain chat models (``init_chat_model``).

The harness talks to :class:`~app.harness.gateway.gateway.LLMClient` in its own canonical message
format (``base.py``). This adapter translates that format to LangChain messages, calls the selected
model, and normalizes the reply into an :class:`LLMResponse`. One cached chat model per model ID.

Behavior carried over from the earlier per-provider SDK adapters (the request bodies are the same):

* **Anthropic** - the system prompt is a cached block and top-level ``cache_control`` caches the
  growing conversation. Run context goes in as a mid-conversation system message, or, with
  ``LLM_SYSTEM_MESSAGES=false``, as a ``<platform_context>`` block in the user turn. Effort is sent as
  ``output_config`` (so LangChain adds no ``thinking`` block the old adapter never sent). The refusal
  fallback (``LLM_REFUSAL_FALLBACK``) is off by default.
* **OpenAI** - Responses API with ``store=False``. Encrypted reasoning items are requested and replayed
  within a run. The system prompt is sent as ``instructions``, run context as a ``developer`` message.
  ``prompt_cache_key`` groups requests that share the cached prefix.
* **Reasoning state** - the model's own ``AIMessage`` (Claude thinking blocks, OpenAI reasoning
  items) is kept as ``raw`` and sent back unchanged to the same provider inside the run.
* **Tools** - provider-format definitions with ``strict: true``. LangChain passes them through.
* **Errors** - LangChain re-raises the SDK exception types, so ``guarded_call`` maps them to typed
  :class:`LLMError` codes behind a per-provider circuit breaker, as before.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from app.core.config import Settings
from app.core.metrics import LLM_TOKENS
from app.core.resilience import CircuitBreaker
from app.harness.gateway._calls import guarded_call
from app.harness.gateway.base import LLMResponse, ModelSpec, Provider, Usage

FALLBACK_BETA = "server-side-fallback-2026-07-01"
PROMPT_CACHE_KEY = "support-agent-v1"
_OPENAI_EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "xhigh"}


# ---------------------------------------------------------------------------- credentials --


def anthropic_credentials_configured(settings: Settings) -> bool:
    """Mirror the SDK's resolution order without contacting the API: key, auth token, CLI profile, WIF."""
    if settings.anthropic_api_key and settings.anthropic_api_key.get_secret_value():
        return True
    env = os.environ
    if env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_PROFILE"):
        return True
    if env.get("ANTHROPIC_FEDERATION_RULE_ID") and (env.get("ANTHROPIC_IDENTITY_TOKEN_FILE") or env.get("ANTHROPIC_IDENTITY_TOKEN")):
        return True
    return (Path.home() / ".config" / "anthropic").is_dir()


def _key(secret: Any) -> str | None:
    return secret.get_secret_value() if secret else None


# ----------------------------------------------------------------------------- translation --


def to_provider_tools(provider: Provider, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Canonical tool definitions -> the provider's own strict format (LangChain passes it through)."""
    if provider == "anthropic":
        return [{"name": t["name"], "description": t["description"], "input_schema": t["input_schema"],
                 "strict": True} for t in tools]
    return [{"type": "function", "name": t["name"], "description": t["description"],
             "parameters": t["input_schema"], "strict": True} for t in tools]


def to_langchain_messages(provider: Provider, messages: list[dict[str, Any]], *,
                          system_messages: bool = True) -> list[BaseMessage]:
    """Canonical conversation (see ``base.py``) -> LangChain messages for one provider.

    The system prompt is not included: the adapter adds it in the provider's own place.
    """
    out: list[BaseMessage] = []
    for m in messages:
        role = m["role"]
        if role == "context":
            if provider == "openai":
                out.append(SystemMessage(m["content"], additional_kwargs={"__openai_role__": "developer"}))
            elif system_messages:
                out.append(SystemMessage(m["content"]))
            else:  # attach to the latest user turn as a tagged block
                block = {"type": "text", "text": f"<platform_context>\n{m['content']}\n</platform_context>"}
                if out and isinstance(out[-1], HumanMessage):
                    prev = out[-1].content
                    out[-1] = HumanMessage(([{"type": "text", "text": prev}] if isinstance(prev, str)
                                            else list(prev)) + [block])
                else:
                    out.append(HumanMessage([block]))
        elif role == "tool":
            out += [ToolMessage(r["content"], tool_call_id=r["tool_call_id"], name=r.get("name"),
                                status="error" if r.get("is_error") else "success") for r in m["results"]]
        elif role == "assistant" and m.get("tool_calls") is not None:
            if m.get("provider") == provider and isinstance(m.get("raw"), AIMessage):
                out.append(m["raw"])  # the model's own turn, reasoning state included, unchanged
            else:  # produced elsewhere (tests / another provider): rebuild plain blocks
                out.append(AIMessage(m.get("content") or "", tool_calls=[
                    {"id": c["id"], "name": c["name"], "args": c["input"], "type": "tool_call"}
                    for c in m["tool_calls"]]))
        elif role == "assistant":
            out.append(AIMessage(m["content"]))
        else:
            out.append(HumanMessage(m["content"]))
    return out


def _tool_uses(msg: AIMessage) -> list[dict[str, Any]]:
    uses = [{"id": c["id"], "name": c["name"], "input": c["args"]} for c in msg.tool_calls]
    uses += [{"id": c.get("id"), "name": c.get("name"), "input": {"_unparseable_arguments": c.get("args")}}
             for c in msg.invalid_tool_calls]
    return uses


def _stop_reason(provider: Provider, msg: AIMessage, has_calls: bool) -> str:
    meta = msg.response_metadata or {}
    if provider == "anthropic":
        return meta.get("stop_reason") or "end_turn"
    if has_calls:
        return "tool_use"
    refused = isinstance(msg.content, list) and any(
        isinstance(b, dict) and b.get("type") == "refusal" for b in msg.content)
    incomplete = (meta.get("incomplete_details") or {}).get("reason")
    if refused or incomplete == "content_filter":
        return "refusal"
    if incomplete == "max_output_tokens":
        return "max_tokens"
    return "end_turn"


def _usage(msg: AIMessage) -> Usage:
    """LangChain's ``input_tokens`` includes cache reads and writes; ``Usage`` excludes both."""
    um = msg.usage_metadata or {}
    details = um.get("input_token_details") or {}
    read, write = details.get("cache_read") or 0, details.get("cache_creation") or 0
    return Usage(input_tokens=max(0, (um.get("input_tokens") or 0) - read - write),
                 output_tokens=um.get("output_tokens") or 0, cache_read_tokens=read, cache_write_tokens=write)


# --------------------------------------------------------------------------------- adapter --


class LangChainAdapter:
    """All of one provider's models, through LangChain. ``http_client`` is for offline tests."""

    def __init__(self, provider: Provider, settings: Settings, *, http_client: Any = None) -> None:
        import anthropic
        import openai

        self.provider: Provider = provider
        self._s = settings
        self._http = http_client
        self._sdk = anthropic if provider == "anthropic" else openai  # exception types for guarded_call
        self._configured = (anthropic_credentials_configured(settings) if provider == "anthropic"
                            else bool(_key(settings.openai_api_key) or os.environ.get("OPENAI_API_KEY")))
        self._breaker = CircuitBreaker(provider, settings.llm_circuit_failure_threshold,
                                       settings.llm_circuit_recovery_s)
        self._models: dict[str, BaseChatModel] = {}

    @property
    def configured(self) -> bool:
        return self._configured

    @property
    def circuit_state(self) -> str:
        return self._breaker.state.value

    def _model(self, spec: ModelSpec) -> BaseChatModel:
        """Built on first use, so a missing key only hides that provider's models."""
        if spec.id not in self._models:
            s = self._s
            if self.provider == "anthropic":
                import anthropic

                # A prebuilt SDK client keeps the SDK's own credential resolution (key, auth token,
                # CLI profile, workload identity) when no key is set.
                kwargs: dict[str, Any] = {"async_client": anthropic.AsyncAnthropic(
                    api_key=_key(s.anthropic_api_key), timeout=s.llm_timeout_s, max_retries=s.llm_max_retries,
                    **({"http_client": self._http} if self._http else {}))}
                if s.llm_refusal_fallback:
                    kwargs["betas"] = [FALLBACK_BETA]
            else:
                kwargs = {"api_key": _key(s.openai_api_key) or os.environ.get("OPENAI_API_KEY"),
                          "timeout": s.llm_timeout_s, "max_retries": s.llm_max_retries,
                          "use_responses_api": True, "output_version": "responses/v1", "store": False,
                          "include": ["reasoning.encrypted_content"],
                          **({"http_async_client": self._http} if self._http else {})}
            self._models[spec.id] = init_chat_model(spec.id, model_provider=self.provider, **kwargs)
        return self._models[spec.id]

    def _call_kwargs(self, spec: ModelSpec, system: str, max_tokens: int, effort: str) -> dict[str, Any]:
        if self.provider == "anthropic":
            kw: dict[str, Any] = {"max_tokens": min(max_tokens, spec.max_output_tokens),
                                  "cache_control": {"type": "ephemeral"}}
            if spec.supports_effort:
                kw["output_config"] = {"effort": effort}
            if self._s.llm_refusal_fallback:
                kw["fallbacks"] = "default"
            return kw
        kw = {"max_tokens": min(max_tokens, spec.max_output_tokens), "instructions": system,
              "prompt_cache_key": PROMPT_CACHE_KEY}
        if spec.supports_effort:
            kw["reasoning"] = {"effort": _OPENAI_EFFORT.get(effort, "medium")}
        return kw

    async def complete(self, *, spec: ModelSpec, purpose: str, system: str, messages: list[dict[str, Any]],
                       tools: list[dict[str, Any]] | None, max_tokens: int, effort: str,
                       tool_choice_none: bool = False) -> LLMResponse:
        lc_messages = to_langchain_messages(self.provider, messages, system_messages=self._s.llm_system_messages)
        if self.provider == "anthropic":
            lc_messages.insert(0, SystemMessage([{"type": "text", "text": system,
                                                   "cache_control": {"type": "ephemeral"}}]))
        bind: dict[str, Any] = {}
        if tools and tool_choice_none:
            bind["tool_choice"] = {"type": "none"} if self.provider == "anthropic" else "none"
        if tools and self.provider == "openai":
            bind["parallel_tool_calls"] = True
        kwargs = self._call_kwargs(spec, system, max_tokens, effort)

        async def call() -> AIMessage:
            if not self._configured:  # guarded_call maps this to LLM_NOT_CONFIGURED
                raise TypeError(f"{self.provider} api_key is not configured")
            model: Any = self._model(spec)
            if tools:
                model = model.bind_tools(to_provider_tools(self.provider, tools), **bind)
            return await model.ainvoke(lc_messages, **kwargs)

        msg = await guarded_call(self._sdk, self._breaker, provider=self.provider, model=spec.id, purpose=purpose,
                                 call=call)
        tool_uses = _tool_uses(msg)
        usage = _usage(msg)
        for kind, n in (("input", usage.input_tokens), ("output", usage.output_tokens),
                        ("cache_read", usage.cache_read_tokens), ("cache_write", usage.cache_write_tokens)):
            LLM_TOKENS.labels(spec.id, kind).inc(n)
        meta = msg.response_metadata or {}
        return LLMResponse(text=msg.text, tool_uses=tool_uses,
                           stop_reason=_stop_reason(self.provider, msg, bool(tool_uses)), raw_content=msg,
                           usage=usage, model=meta.get("model_name") or meta.get("model") or spec.id,
                           provider=self.provider, request_id=meta.get("id"))

