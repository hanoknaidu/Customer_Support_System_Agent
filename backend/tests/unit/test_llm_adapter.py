"""The real Anthropic adapter, exercised offline: the SDK serializes our request for real, a mock
transport captures the wire body and returns canned Messages API responses."""

from __future__ import annotations

import json

import anthropic
import httpx2
import pytest

from app.agent.intent import CLASSIFIER_SYSTEM, intent_json_schema
from app.agent.llm import FALLBACK_BETA, AnthropicLLM, LLMError
from app.agent.prompts import build_system_prompt
from app.agent.tools.registry import anthropic_tools
from tests.conftest import make_settings


def _message(content: list[dict], stop_reason: str = "end_turn") -> dict:
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": content, "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 1200, "output_tokens": 80, "cache_read_input_tokens": 9000,
                      "cache_creation_input_tokens": 0}}


def _adapter(handler) -> tuple[AnthropicLLM, list[dict]]:
    seen: list[dict] = []

    def capture(request: httpx2.Request) -> httpx2.Response:
        seen.append({"url": str(request.url), "headers": dict(request.headers), "body": json.loads(request.content)})
        return handler(request)

    llm = AnthropicLLM(make_settings(llm_max_retries=0))
    llm._client = anthropic.AsyncAnthropic(api_key="sk-test", max_retries=0,
                                           http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(capture)))
    return llm, seen


async def test_agent_request_shape_and_tool_use_parsing():
    reply = _message([{"type": "thinking", "thinking": "", "signature": "sig"},
                      {"type": "tool_use", "id": "toolu_1", "name": "get_order_tracking",
                       "input": {"order_number": "ORD-100001"}}], stop_reason="tool_use")
    llm, seen = _adapter(lambda r: httpx2.Response(200, json=reply))
    s = make_settings()
    messages = [{"role": "user", "content": "Where is ORD-100001?"},
                {"role": "system", "content": "Platform context for this turn ..."}]
    resp = await llm.complete(purpose="agent", system=build_system_prompt(s), messages=messages,
                              tools=anthropic_tools(True), max_tokens=s.llm_max_tokens, effort="medium")

    body = seen[0]["body"]
    assert seen[0]["url"].endswith("/v1/messages")
    assert FALLBACK_BETA in seen[0]["headers"]["anthropic-beta"] and body["fallbacks"] == "default"
    assert body["model"] == "claude-opus-5-5" and body["output_config"] == {"effort": "medium"}
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"} and body["cache_control"] == {"type": "ephemeral"}
    assert "thinking" not in body and "temperature" not in body and "tool_choice" not in body
    assert body["messages"][1]["role"] == "system" and len(body["tools"]) == 28 and body["tools"][0]["strict"] is True

    assert resp.stop_reason == "tool_use" and resp.tool_uses == [
        {"id": "toolu_1", "name": "get_order_tracking", "input": {"order_number": "ORD-100001"}}]
    assert resp.usage.cache_read_tokens == 9000 and resp.raw_content[0].type == "thinking"  # appended back unchanged


async def test_classifier_uses_structured_output_and_forced_answer_disables_tools():
    llm, seen = _adapter(lambda r: httpx2.Response(200, json=_message([{"type": "text", "text": '{"intent":"other"}'}])))
    await llm.complete(purpose="intent", system=CLASSIFIER_SYSTEM, messages=[{"role": "user", "content": "hi"}],
                       tools=None, max_tokens=2048, effort="low", json_schema=intent_json_schema())
    fmt = seen[0]["body"]["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False
    await llm.complete(purpose="agent", system="s", messages=[{"role": "user", "content": "x"}],
                       tools=anthropic_tools(True), max_tokens=100, effort="medium", tool_choice_none=True)
    assert seen[1]["body"]["tool_choice"] == {"type": "none"}


@pytest.mark.parametrize(("status", "code"), [(429, "LLM_RATE_LIMITED"), (529, "LLM_UPSTREAM_ERROR"),
                                              (400, "LLM_BAD_REQUEST"), (401, "LLM_AUTH_ERROR")])
async def test_errors_map_to_typed_llm_errors(status, code):
    err = {"type": "error", "error": {"type": "x", "message": "nope"}}
    llm, _ = _adapter(lambda r: httpx2.Response(status, json=err))
    with pytest.raises(LLMError) as exc:
        await llm.complete(purpose="agent", system="s", messages=[{"role": "user", "content": "x"}], tools=None,
                           max_tokens=10, effort="low")
    assert exc.value.code == code


async def test_circuit_opens_after_repeated_upstream_failures():
    llm, seen = _adapter(lambda r: httpx2.Response(503, json={"type": "error", "error": {"type": "x", "message": "x"}}))
    for _ in range(make_settings().llm_circuit_failure_threshold):
        with pytest.raises(LLMError):
            await llm.complete(purpose="agent", system="s", messages=[{"role": "user", "content": "x"}], tools=None,
                               max_tokens=10, effort="low")
    n = len(seen)
    with pytest.raises(LLMError) as exc:
        await llm.complete(purpose="agent", system="s", messages=[{"role": "user", "content": "x"}], tools=None,
                           max_tokens=10, effort="low")
    assert exc.value.code == "LLM_CIRCUIT_OPEN" and len(seen) == n  # failed fast, no request sent
    assert llm.circuit_state == "open"


async def test_missing_credentials_are_reported_not_crashed(monkeypatch, tmp_path):
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    llm = AnthropicLLM(make_settings(anthropic_api_key=None))
    assert llm.available is False and "ANTHROPIC_API_KEY" in llm.unavailable_reason
    with pytest.raises(LLMError) as exc:
        await llm.complete(purpose="agent", system="s", messages=[{"role": "user", "content": "x"}], tools=None,
                           max_tokens=10, effort="low")
    assert exc.value.code == "LLM_NOT_CONFIGURED"
