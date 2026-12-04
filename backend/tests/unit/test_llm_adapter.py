"""The model gateway and both provider adapters, exercised offline: the real SDKs serialize our
requests, a mock transport captures the wire body and returns canned provider responses."""

from __future__ import annotations

import json

import anthropic
import httpx2
import openai
import pytest

from app.agent.llm import CATALOG_BY_ID, LLMError, LLMGateway, LLMResponse, ModelNotAvailableError
from app.agent.llm.anthropic_adapter import FALLBACK_BETA, AnthropicAdapter
from app.agent.llm.openai_adapter import OpenAIAdapter
from app.agent.prompts import build_system_prompt
from app.agent.tools.registry import tool_definitions
from tests.conftest import make_settings

SONNET, OPUS, SOL = CATALOG_BY_ID["claude-sonnet-5-5"], CATALOG_BY_ID["claude-opus-5-5"], CATALOG_BY_ID["gpt-6.2-sol"]

# A canonical in-run conversation: history, the new message, run context, one tool round.
CONVERSATION = [
    {"role": "user", "content": "Hi"},
    {"role": "assistant", "content": "Good afternoon. How may I help you?"},
    {"role": "user", "content": "Where is ORD-100001?"},
    {"role": "context", "content": "Platform context for this turn ..."},
    {"role": "assistant", "content": "", "tool_calls": [{"id": "call_1", "name": "get_order",
                                                          "input": {"order_number": "ORD-100001", "include": []}}],
     "provider": "scripted", "raw": None},
    {"role": "tool", "results": [{"tool_call_id": "call_1", "name": "get_order", "content": '{"status":"shipped"}',
                                  "is_error": False}]},
]


def _capture(handler, seen):
    def capture(request: httpx2.Request) -> httpx2.Response:
        seen.append({"url": str(request.url), "headers": dict(request.headers), "body": json.loads(request.content)})
        return handler(request)
    return capture


# ------------------------------------------------------------------------------ Anthropic --


def _anthropic_msg(content: list[dict], stop_reason: str = "end_turn") -> dict:
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
            "content": content, "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 1200, "output_tokens": 80, "cache_read_input_tokens": 9000,
                      "cache_creation_input_tokens": 0}}


def _anthropic(handler, **settings) -> tuple[AnthropicAdapter, list[dict]]:
    seen: list[dict] = []
    adapter = AnthropicAdapter(make_settings(llm_max_retries=0, **settings))
    adapter._client = anthropic.AsyncAnthropic(
        api_key="sk-test", max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(_capture(handler, seen))))
    return adapter, seen


async def test_anthropic_request_shape_and_tool_use_parsing():
    reply = _anthropic_msg([{"type": "thinking", "thinking": "", "signature": "sig"},
                            {"type": "tool_use", "id": "toolu_1", "name": "check_eligibility",
                             "input": {"order_number": "ORD-100001", "action": "cancel", "reason": "not_applicable"}}],
                           stop_reason="tool_use")
    adapter, seen = _anthropic(lambda r: httpx2.Response(200, json=reply))
    s = make_settings()
    resp = await adapter.complete(spec=SONNET, purpose="agent", system=build_system_prompt(s), messages=CONVERSATION,
                                  tools=tool_definitions(), max_tokens=s.llm_max_tokens, effort="medium")

    body = seen[0]["body"]
    assert body["model"] == "claude-sonnet-5-5" and body["output_config"] == {"effort": "medium"}
    assert "fallbacks" not in body and FALLBACK_BETA not in seen[0]["headers"].get("anthropic-beta", "")
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"} and body["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in body and "tool_choice" not in body
    assert len(body["tools"]) == 13 and all(t["strict"] is True for t in body["tools"])
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["user", "assistant", "user", "system", "assistant", "user"]
    assert body["messages"][4]["content"][0]["type"] == "tool_use"
    assert body["messages"][5]["content"][0] == {"type": "tool_result", "tool_use_id": "call_1",
                                                  "content": '{"status":"shipped"}'}

    assert resp.stop_reason == "tool_use" and resp.provider == "anthropic" and resp.tool_uses[0]["id"] == "toolu_1"
    assert resp.usage.cache_read_tokens == 9000 and resp.raw_content[0].type == "thinking"  # replayed unchanged


async def test_anthropic_replays_its_own_raw_content_and_can_inline_context():
    adapter, seen = _anthropic(lambda r: httpx2.Response(200, json=_anthropic_msg([{"type": "text", "text": "ok"}])),
                               llm_system_messages=False)
    raw = [{"type": "thinking", "thinking": "", "signature": "sig"},
           {"type": "tool_use", "id": "toolu_9", "name": "get_account", "input": {}}]
    messages = [{"role": "user", "content": "balance?"}, {"role": "context", "content": "ctx"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "toolu_9", "name": "get_account", "input": {}}],
                 "provider": "anthropic", "raw": raw},
                {"role": "tool", "results": [{"tool_call_id": "toolu_9", "name": "get_account", "content": "{}",
                                              "is_error": True}]}]
    await adapter.complete(spec=SONNET, purpose="agent", system="s", messages=messages, tools=tool_definitions(),
                           max_tokens=100, effort="low")
    msgs = seen[0]["body"]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]  # context folded into the user turn
    assert "<platform_context>" in msgs[0]["content"][1]["text"]
    assert msgs[1]["content"] == raw and msgs[2]["content"][0]["is_error"] is True


async def test_anthropic_refusal_fallback_only_when_enabled():
    adapter, seen = _anthropic(lambda r: httpx2.Response(200, json=_anthropic_msg([{"type": "text", "text": "ok"}])),
                               llm_refusal_fallback=True)
    await adapter.complete(spec=OPUS, purpose="agent", system="s", messages=[{"role": "user", "content": "x"}],
                           tools=None, max_tokens=10, effort="low")
    assert seen[0]["body"]["fallbacks"] == "default" and FALLBACK_BETA in seen[0]["headers"]["anthropic-beta"]


@pytest.mark.parametrize(("status", "code"), [(429, "LLM_RATE_LIMITED"), (529, "LLM_UPSTREAM_ERROR"),
                                              (400, "LLM_BAD_REQUEST"), (401, "LLM_AUTH_ERROR")])
async def test_anthropic_errors_map_to_typed_llm_errors(status, code):
    err = {"type": "error", "error": {"type": "x", "message": "nope"}}
    adapter, _ = _anthropic(lambda r: httpx2.Response(status, json=err))
    with pytest.raises(LLMError) as exc:
        await adapter.complete(spec=SONNET, purpose="agent", system="s", messages=[{"role": "user", "content": "x"}],
                               tools=None, max_tokens=10, effort="low")
    assert exc.value.code == code and exc.value.details["provider"] == "anthropic"


async def test_anthropic_circuit_opens_after_repeated_upstream_failures():
    adapter, seen = _anthropic(lambda r: httpx2.Response(503, json={"type": "error", "error": {"type": "x", "message": "x"}}))
    call = dict(spec=SONNET, purpose="agent", system="s", messages=[{"role": "user", "content": "x"}], tools=None,
                max_tokens=10, effort="low")
    for _ in range(make_settings().llm_circuit_failure_threshold):
        with pytest.raises(LLMError):
            await adapter.complete(**call)
    n = len(seen)
    with pytest.raises(LLMError) as exc:
        await adapter.complete(**call)
    assert exc.value.code == "LLM_CIRCUIT_OPEN" and len(seen) == n  # failed fast, no request sent
    assert adapter.circuit_state == "open"


# ------------------------------------------------------------------------------ OpenAI -----


def _openai_response(output: list[dict], *, status: str = "completed", incomplete: str | None = None) -> dict:
    return {"id": "resp_1", "object": "response", "created_at": 1764000000, "model": "gpt-6.2-sol",
            "status": status, "output": output, "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "incomplete_details": {"reason": incomplete} if incomplete else None, "error": None,
            "instructions": None, "metadata": {}, "temperature": None, "top_p": None,
            "usage": {"input_tokens": 3000, "input_tokens_details": {"cached_tokens": 2500}, "output_tokens": 50,
                      "output_tokens_details": {"reasoning_tokens": 10}, "total_tokens": 3050}}


def _openai(handler, **settings) -> tuple[OpenAIAdapter, list[dict]]:
    seen: list[dict] = []
    adapter = OpenAIAdapter(make_settings(llm_max_retries=0, **settings))
    adapter._client = openai.AsyncOpenAI(
        api_key="sk-test", max_retries=0,
        http_client=openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(_capture(handler, seen))))
    return adapter, seen


async def test_openai_request_shape_and_function_call_parsing():
    out = [{"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "enc"},
           {"type": "function_call", "id": "fc_1", "call_id": "call_9", "name": "find_orders",
            "arguments": json.dumps({"status": "any", "placed_from": None, "placed_to": None, "page": 1}),
            "status": "completed"}]
    adapter, seen = _openai(lambda r: httpx2.Response(200, json=_openai_response(out)))
    s = make_settings()
    resp = await adapter.complete(spec=SOL, purpose="agent", system=build_system_prompt(s), messages=CONVERSATION,
                                  tools=tool_definitions(), max_tokens=s.llm_max_tokens, effort="medium")

    assert seen[0]["url"].endswith("/v1/responses")
    body = seen[0]["body"]
    assert body["model"] == "gpt-6.2-sol" and body["instructions"].startswith("You are the customer support")
    assert body["store"] is False and body["include"] == ["reasoning.encrypted_content"]
    assert body["reasoning"] == {"effort": "medium"} and body["parallel_tool_calls"] is True
    assert len(body["tools"]) == 13 and body["tools"][0]["type"] == "function" and body["tools"][0]["strict"] is True
    kinds = [i.get("role") or i["type"] for i in body["input"]]
    assert kinds == ["user", "assistant", "user", "developer", "function_call", "function_call_output"]
    assert body["input"][5] == {"type": "function_call_output", "call_id": "call_1", "output": '{"status":"shipped"}'}

    assert resp.stop_reason == "tool_use" and resp.provider == "openai"
    assert resp.tool_uses == [{"id": "call_9", "name": "find_orders",
                               "input": {"status": "any", "placed_from": None, "placed_to": None, "page": 1}}]
    # input_tokens normalized to exclude cache reads, like Anthropic's
    assert (resp.usage.input_tokens, resp.usage.cache_read_tokens, resp.usage.output_tokens) == (500, 2500, 50)


async def test_openai_replays_reasoning_items_and_maps_stop_reasons():
    msg = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
           "content": [{"type": "output_text", "text": "Your order has shipped.", "annotations": []}]}
    adapter, seen = _openai(lambda r: httpx2.Response(200, json=_openai_response([msg])))
    first = await adapter.complete(spec=SOL, purpose="agent", system="s", messages=[{"role": "user", "content": "x"}],
                                   tools=None, max_tokens=10, effort="max")
    assert first.text == "Your order has shipped." and first.stop_reason == "end_turn"
    assert seen[0]["body"]["reasoning"] == {"effort": "xhigh"}

    raw = [{"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "enc"},
           {"type": "function_call", "id": "fc_1", "call_id": "call_2", "name": "get_account", "arguments": "{}"}]
    messages = [{"role": "user", "content": "x"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "call_2", "name": "get_account", "input": {}}],
                 "provider": "openai", "raw": raw},
                {"role": "tool", "results": [{"tool_call_id": "call_2", "name": "get_account", "content": "{}",
                                              "is_error": False}]}]
    await adapter.complete(spec=SOL, purpose="agent", system="s", messages=messages, tools=tool_definitions(),
                           max_tokens=10, effort="low", tool_choice_none=True)
    body = seen[1]["body"]
    assert body["input"][1:3] == raw and body["tool_choice"] == "none"

    refusal = {"type": "message", "id": "m", "role": "assistant", "status": "completed",
               "content": [{"type": "refusal", "refusal": "I can't help with that."}]}
    adapter, _ = _openai(lambda r: httpx2.Response(200, json=_openai_response([refusal])))
    r = await adapter.complete(spec=SOL, purpose="agent", system="s", messages=[{"role": "user", "content": "x"}],
                               tools=None, max_tokens=10, effort="low")
    assert r.stop_reason == "refusal"
    adapter, _ = _openai(lambda r: httpx2.Response(200, json=_openai_response([], status="incomplete",
                                                                              incomplete="max_output_tokens")))
    r = await adapter.complete(spec=SOL, purpose="agent", system="s", messages=[{"role": "user", "content": "x"}],
                               tools=None, max_tokens=10, effort="low")
    assert r.stop_reason == "max_tokens"


@pytest.mark.parametrize(("status", "code"), [(429, "LLM_RATE_LIMITED"), (500, "LLM_UPSTREAM_ERROR"),
                                              (400, "LLM_BAD_REQUEST"), (401, "LLM_AUTH_ERROR")])
async def test_openai_errors_map_to_typed_llm_errors(status, code):
    adapter, _ = _openai(lambda r: httpx2.Response(status, json={"error": {"message": "nope", "type": "x"}}))
    with pytest.raises(LLMError) as exc:
        await adapter.complete(spec=SOL, purpose="agent", system="s", messages=[{"role": "user", "content": "x"}],
                               tools=None, max_tokens=10, effort="low")
    assert exc.value.code == code and exc.value.details["provider"] == "openai"


# ------------------------------------------------------------------------------ gateway ----


class _FakeAdapter:
    def __init__(self, provider: str, configured: bool = True) -> None:
        self.provider, self.configured, self.circuit_state, self.calls = provider, configured, "closed", []

    async def complete(self, *, spec, **_):
        self.calls.append(spec.id)
        return LLMResponse(text="ok", tool_uses=[], stop_reason="end_turn", model=spec.id, provider=self.provider)


async def test_gateway_routes_to_the_selected_models_provider_only():
    a, o = _FakeAdapter("anthropic"), _FakeAdapter("openai")
    gw = LLMGateway(make_settings(), {"anthropic": a, "openai": o})
    for model_id in ("gpt-6.2-sol", "claude-haiku-5-5", "gpt-6-luna"):
        await gw.complete(model=gw.resolve(model_id), purpose="agent", system="s", messages=[], tools=None,
                          max_tokens=10, effort="low")
    assert o.calls == ["gpt-6.2-sol", "gpt-6-luna"] and a.calls == ["claude-haiku-5-5"]
    assert gw.resolve(None).id == "claude-sonnet-5-5"  # LLM_DEFAULT_MODEL


def test_gateway_rejects_unknown_disabled_and_keyless_models():
    gw = LLMGateway(make_settings(llm_models="claude-sonnet-5-5,gpt-6.2-sol"),
                    {"anthropic": _FakeAdapter("anthropic"), "openai": _FakeAdapter("openai", configured=False)})
    assert [m.id for m in gw.models()] == ["claude-sonnet-5-5"]
    for bad in ("gpt-6.2-sol", "claude-opus-5-5", "gpt-4o", "anything"):  # keyless, not enabled, unknown
        with pytest.raises(ModelNotAvailableError) as exc:
            gw.resolve(bad)
        assert exc.value.status_code == 422 and exc.value.details["available"] == ["claude-sonnet-5-5"]


def test_gateway_default_falls_back_to_first_available_and_reports_unavailable():
    gw = LLMGateway(make_settings(), {"anthropic": _FakeAdapter("anthropic", configured=False),
                                      "openai": _FakeAdapter("openai")})
    assert gw.resolve(None).id == "gpt-6.2-sol"  # default's provider has no key
    none = LLMGateway(make_settings(), {"anthropic": _FakeAdapter("anthropic", False),
                                        "openai": _FakeAdapter("openai", False)})
    assert not none.available and "ANTHROPIC_API_KEY" in none.unavailable_reason
    with pytest.raises(LLMError) as exc:
        none.resolve(None)
    assert exc.value.code == "AGENT_UNAVAILABLE"


def test_missing_openai_key_hides_openai_models_without_breaking_startup(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    adapter = OpenAIAdapter(make_settings(openai_api_key=None))
    assert adapter.configured is False


async def test_missing_anthropic_credentials_are_reported_not_crashed(monkeypatch, tmp_path):
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    adapter = AnthropicAdapter(make_settings(anthropic_api_key=None))
    assert adapter.configured is False
    with pytest.raises(LLMError) as exc:
        await adapter.complete(spec=SONNET, purpose="agent", system="s", messages=[{"role": "user", "content": "x"}],
                               tools=None, max_tokens=10, effort="low")
    assert exc.value.code == "LLM_NOT_CONFIGURED"
