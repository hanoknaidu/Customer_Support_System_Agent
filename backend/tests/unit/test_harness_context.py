"""Harness round 2 (docs/AGENT_HARNESS_PLAN.md): compress framework, scratchpad, decision log."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from app.harness.context.compaction import DIGEST_HEADER, compact_if_needed, tool_budget, tool_tokens
from app.harness.context.history import ConversationHistory, Turn, group_turns, plan_history, roll_plan
from app.harness.decision_log import DecisionLog, RunEntry, run_label
from app.harness.gateway import CATALOG_BY_ID, LLMError
from app.harness.gateway.langchain_adapter import LangChainAdapter
from app.harness.scratchpad import Scratchpad
from app.harness.tools.registry import tool_definitions
from tests.conftest import ScriptedLLM, make_settings

LIMIT, KEEP = 5, 2
MODEL = CATALOG_BY_ID["claude-sonnet-5-5"]


def turns(n: int, start: int = 1) -> list[Turn]:
    return [Turn([{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": f"a{i}"}], uuid.uuid4())
            for i in range(start, start + n)]


# ------------------------------------------------------------------------------ trigger 1 --


@pytest.mark.parametrize("prior", [0, 1, 5])
def test_up_to_the_limit_every_prior_turn_is_verbatim(prior):
    plan = plan_history(ConversationHistory(turns=turns(prior)), limit=LIMIT, keep=KEEP)
    assert plan.mode == "verbatim" and len(plan.messages) == 2 * prior and plan.dropped_turns == 0


def test_turn_six_is_untouched_and_turn_seven_gets_summary_plus_last_two():
    # Message 6: five prior turns -> nothing happens.
    assert plan_history(ConversationHistory(turns=turns(5)), limit=LIMIT, keep=KEEP).mode == "verbatim"
    # After turn 6 the background roll folds turns 1-4 and keeps 5-6.
    six = ConversationHistory(turns=turns(6))
    roll = roll_plan(ConversationHistory(turns=six.turns[:4]), pending_turns=6, limit=LIMIT, keep=KEEP)
    assert roll is not None and len(roll.fold) == 4 and roll.new_turn_count == 4
    assert roll.through_id == six.turns[3].last_message_id
    # Message 7 sees: summary of 1-4 + turns 5-6 verbatim.
    seven = ConversationHistory(summary="S", summarized_turns=4, turns=six.turns[4:])
    plan = plan_history(seven, limit=LIMIT, keep=KEEP)
    assert plan.mode == "summary" and plan.summary == "S" and plan.total_prior_turns == 6
    assert [m["content"] for m in plan.messages] == ["q5", "a5", "q6", "a6"]


def test_no_roll_at_or_below_the_limit():
    assert roll_plan(ConversationHistory(turns=turns(3)), pending_turns=5, limit=LIMIT, keep=KEEP) is None
    assert roll_plan(ConversationHistory(summary="S", summarized_turns=4, turns=[]), pending_turns=2, limit=LIMIT,
                     keep=KEEP) is None


def test_rolling_folds_only_the_new_turn():
    h = ConversationHistory(summary="S", summarized_turns=4, turns=turns(1, start=5))
    roll = roll_plan(h, pending_turns=3, limit=LIMIT, keep=KEEP)
    assert roll is not None and [t.messages[0]["content"] for t in roll.fold] == ["q5"] and roll.new_turn_count == 5


def test_a_backlog_is_folded_oldest_first_in_batches():
    # Rolls failed for 12 turns: 14 unsummarized, the oldest batch read forward from the cursor.
    batch = ConversationHistory(turns=turns(10))
    roll = roll_plan(batch, pending_turns=14, limit=LIMIT, keep=KEEP, more=True)
    # The batch hit its cap, so its last turn may be cut short and waits for the next batch.
    assert roll is not None and [t.messages[0]["content"] for t in roll.fold] == [f"q{i}" for i in range(1, 10)]
    assert roll.new_turn_count == 9 and roll.through_id == batch.turns[8].last_message_id
    # The next batch resumes at turn 10 and, being complete, folds through turn 12 (13-14 stay verbatim).
    rest = ConversationHistory(summary="S", summarized_turns=9, turns=turns(3, start=10))
    roll = roll_plan(rest, pending_turns=5, limit=LIMIT, keep=KEEP)
    assert roll is not None and roll.fold[0].messages[0]["content"] == "q10" and roll.new_turn_count == 12


def test_a_full_batch_with_one_turn_still_makes_progress():
    one = ConversationHistory(turns=turns(1))
    roll = roll_plan(one, pending_turns=8, limit=LIMIT, keep=KEEP, more=True)
    assert roll is not None and len(roll.fold) == 1


def test_a_lagging_summary_keeps_one_extra_turn_then_truncates():
    lag = plan_history(ConversationHistory(summary="S", summarized_turns=4, turns=turns(3, 5)), limit=LIMIT, keep=KEEP)
    assert lag.mode == "summary_lagging" and lag.verbatim_turns == 3
    # Background roll failed from the start: no summary, 8 prior turns -> last K + 1 verbatim, rest dropped.
    trunc = plan_history(ConversationHistory(turns=turns(8)), limit=LIMIT, keep=KEEP)
    assert trunc.mode == "truncated" and trunc.verbatim_turns == 3 and trunc.dropped_turns == 5
    assert trunc.messages[0]["content"] == "q6" and "truncated" in trunc.describe()


def test_group_turns_drops_leading_replies_and_tracks_the_last_message():
    E = SimpleNamespace
    ids = [uuid.uuid4() for _ in range(4)]
    rows = [E(role="assistant", content="orphan", message_id=ids[0]), E(role="user", content="q", message_id=ids[1]),
            E(role="assistant", content="a", message_id=ids[2]), E(role="user", content="q2", message_id=ids[3])]
    got = group_turns(rows)
    assert [len(t.messages) for t in got] == [2, 1] and got[0].last_message_id == ids[2]


# ------------------------------------------------------------------------------ trigger 2 --


def _run_messages(n_iterations: int, payload_chars: int) -> list[dict]:
    msgs: list[dict] = [{"role": "user", "content": "status?"}, {"role": "context", "content": "ctx"}]
    for i in range(n_iterations):
        call = {"id": f"call_{i}", "name": "get_order", "input": {"order_number": f"ORD-10000{i}"}}
        raw = AIMessage([{"type": "thinking", "thinking": "t", "signature": f"sig{i}"}, {"type": "tool_use", **call}],
                        tool_calls=[{"id": call["id"], "name": call["name"], "args": call["input"], "type": "tool_call"}])
        msgs.append({"role": "assistant", "content": "", "tool_calls": [call], "provider": "anthropic", "raw": raw})
        body = {"order_number": f"ORD-10000{i}", "status": "delivered", "notes": "x" * payload_chars}
        msgs.append({"role": "tool", "results": [{"tool_call_id": f"call_{i}", "name": "get_order",
                                                  "content": json.dumps(body), "is_error": False}]})
    return msgs


async def _wire(provider: str, messages: list[dict]) -> dict:
    """The request body the real adapter (LangChain + SDK) sends for these messages, captured offline."""
    import anthropic
    import httpx2
    import openai

    seen: list[dict] = []
    if provider == "anthropic":
        reply = {"id": "m", "type": "message", "role": "assistant", "model": MODEL.id, "stop_reason": "end_turn",
                 "content": [{"type": "text", "text": "ok"}], "stop_sequence": None,
                 "usage": {"input_tokens": 1, "output_tokens": 1}}
        sdk, spec = anthropic, MODEL
    else:
        reply = {"id": "r", "object": "response", "created_at": 1, "model": "gpt-6.2-sol", "status": "completed",
                 "output": [], "parallel_tool_calls": True, "tool_choice": "auto", "tools": [], "error": None,
                 "incomplete_details": None, "instructions": None, "metadata": {}, "temperature": None, "top_p": None}
        sdk, spec = openai, CATALOG_BY_ID["gpt-6.2-sol"]

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json=reply)

    http = sdk.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    adapter = LangChainAdapter(provider, make_settings(llm_max_retries=0), http_client=http)
    await adapter.complete(spec=spec, purpose="agent", system="s", messages=messages, tools=tool_definitions(),
                           max_tokens=100, effort="low")
    return seen[0]


async def _compact(messages, llm, budget_tokens):
    schema = tool_definitions()
    # Choose a budget so that definitions fit but a few results do not.
    context_budget = int((tool_tokens([], schema) + budget_tokens) / 0.2)
    return await compact_if_needed(messages, tools_schema=schema, llm=llm, model=MODEL,
                                   context_budget=context_budget, share=0.2, max_tokens=800)


def test_budget_is_a_share_of_the_working_budget_capped_by_the_window():
    assert tool_budget(MODEL, context_budget=64_000, share=0.2) == 12_800
    assert tool_budget(MODEL, context_budget=10_000_000, share=0.2) == 200_000


async def test_under_budget_nothing_changes():
    llm = ScriptedLLM(make_settings())
    msgs = _run_messages(2, 100)
    out, event = await _compact(msgs, llm, budget_tokens=5_000)
    assert event is None and out is msgs and llm.summary_calls == []


async def test_over_budget_older_results_are_stubbed_and_pairs_survive():
    llm = ScriptedLLM(make_settings())
    msgs = _run_messages(3, 3_000)
    out, event = await _compact(msgs, llm, budget_tokens=2_000)
    assert event is not None and event.results_compacted == 2 and event.digest_source == "model"
    assert event.after_tokens < event.before_tokens
    tools = [m for m in out if m["role"] == "tool"]
    assert [json.loads(t["results"][0]["content"]).get("compacted") for t in tools] == [True, True, None]
    assert json.loads(tools[0]["results"][0]["content"])["order_number"] == "ORD-100000"  # decision fields kept
    assert tools[-1] == msgs[-1]  # latest iteration untouched
    assert [m.get("raw") for m in out if m["role"] == "assistant"] == [m["raw"] for m in msgs if m["role"] == "assistant"]
    assert out[-1]["role"] == "context" and out[-1]["content"].startswith(DIGEST_HEADER)
    assert llm.summary_calls[0]["model"] == MODEL.id and llm.summary_calls[0]["tools"] is None
    assert "ORD-100000" in llm.summary_calls[0]["content"]

    # Both providers still accept the compacted run: every call paired with its result, thinking
    # blocks replayed unchanged, the digest sent in place as a mid-conversation system message.
    anth = (await _wire("anthropic", out))["messages"]
    uses = [b["id"] for m in anth if m["role"] == "assistant" for b in m["content"] if b.get("type") == "tool_use"]
    results = [b["tool_use_id"] for m in anth if m["role"] == "user" and isinstance(m["content"], list)
               for b in m["content"] if b.get("type") == "tool_result"]
    assert uses == results == ["call_0", "call_1", "call_2"]
    assert [b["signature"] for m in anth if m["role"] == "assistant" for b in m["content"]
            if b.get("type") == "thinking"] == ["sig0", "sig1", "sig2"]
    assert anth[-1]["role"] == "system" and anth[-1]["content"].startswith(DIGEST_HEADER)
    oai = (await _wire("openai", out))["input"]
    assert ([i["call_id"] for i in oai if i.get("type") == "function_call"]
            == [i["call_id"] for i in oai if i.get("type") == "function_call_output"] == ["call_0", "call_1", "call_2"])
    assert oai[-1]["role"] == "developer" and oai[-1]["content"].startswith(DIGEST_HEADER)


async def test_a_second_compaction_merges_into_one_digest():
    llm = ScriptedLLM(make_settings())
    out, _ = await _compact(_run_messages(3, 3_000), llm, budget_tokens=2_000)
    more = _run_messages(5, 3_000)[-4:]  # two more iterations (ids call_3, call_4)
    out2, event = await _compact(out + more, llm, budget_tokens=2_000)
    assert event is not None and event.results_compacted == 2  # call_2 and call_3; call_0/1 already compacted
    assert len([m for m in out2 if m.get("digest")]) == 1
    assert "SUMMARY 1" in llm.summary_calls[1]["content"]  # previous digest fed back in


async def test_summarizer_failure_falls_back_to_a_deterministic_digest():
    llm = ScriptedLLM(make_settings())
    llm.summary_error = LLMError("down", code="LLM_TIMEOUT")
    out, event = await _compact(_run_messages(3, 3_000), llm, budget_tokens=2_000)
    assert event is not None and event.digest_source == "fallback" and event.error == "LLM_TIMEOUT"
    assert "ORD-100000" in out[-1]["content"] and "x" * 50 not in out[-1]["content"]


async def test_a_summary_cut_off_at_the_token_cap_is_rejected():
    from app.harness.context.summarizer import SummaryError, summarize

    llm = ScriptedLLM(make_settings())
    llm.summary_stop_reason = "max_tokens"
    with pytest.raises(SummaryError, match="SUMMARY_TRUNCATED"):
        await summarize(llm, MODEL, purpose="summarize_history", system="s", previous=None, body="b", max_tokens=10)


async def test_only_the_latest_results_over_budget_is_reported_not_compacted():
    llm = ScriptedLLM(make_settings())
    out, event = await _compact(_run_messages(1, 20_000), llm, budget_tokens=500)
    assert event is not None and event.results_compacted == 0 and event.digest_source == "none"
    assert llm.summary_calls == []


# ------------------------------------------------------------------------------ scratchpad + log


def test_scratchpad_keeps_decision_facts_only():
    pad = Scratchpad()
    pad.observe_tool({"input": {"order_number": "ORD-100001"}},
                     {"name": "check_eligibility", "is_error": False,
                      "content": json.dumps({"verdict": "eligible", "policy_ids": ["REF-001"], "long": "x" * 999})})
    assert pad.order_numbers_seen == ["ORD-100001"]
    assert pad.facts == [{"tool": "check_eligibility", "verdict": "eligible", "policy_ids": ["REF-001"]}]
    pad.observe_tool({"input": {}}, {"name": "get_order", "content": json.dumps(
        {"order": {"order_number": "ORD-100002", "status": "shipped"}, "tracking": {"status": "in_transit"}})})
    assert pad.facts[-1] == {"tool": "get_order", "order.order_number": "ORD-100002", "order.status": "shipped",
                             "tracking.status": "in_transit"}
    assert pad.order_numbers_seen == ["ORD-100001", "ORD-100002"]


def _entry(pad: Scratchpad, request: str = "where is ORD-100001?") -> RunEntry:
    return RunEntry(run_id=uuid.uuid4(), started=datetime(2026, 12, 3, 14, 5, 12, tzinfo=UTC), session_id="S1",
                    trigger="chat", model="claude-sonnet-5-5", request=request, status="completed", scratchpad=pad,
                    llm_calls=2, tool_calls=1, input_tokens=4210, output_tokens=312, duration_ms=3100)


def test_decision_log_entry_format_and_redaction():
    pad = Scratchpad(request_name="order_tracking")
    pad.decide("decision", "history_context", detail="6 prior turns > limit | summary")
    pad.decide("tool_call", "get_order", detail="email jordan.lee@example.com")
    pad.exit = {"stop_reason": "completed", "iterations": 2}
    e = _entry(pad, request="card 4111 1111 1111 1111 and mail jordan.lee@example.com")
    text = e.render()
    assert text.startswith(f"## {run_label(e.run_id, e.started)} · 2026-12-03 14:05:12 UTC · order_tracking")
    assert run_label(e.run_id, e.started) == f"RUN-20261203-{e.run_id.hex[:6]}"
    assert "4111" not in text and "jordan.lee@example.com" not in text
    assert "| 1 | decision | history_context | success | 6 prior turns > limit \\| summary |" in text
    assert "stop_reason: completed · iterations: 2" in text


async def test_decision_log_is_off_by_default_and_appends_with_one_header(tmp_path):
    assert not DecisionLog(None).enabled
    await DecisionLog(None).write("ignored")
    path = tmp_path / "var" / "decision_log.md"
    log = DecisionLog(path)
    await log.write_run(_entry(Scratchpad()))
    await log.write_run(_entry(Scratchpad()))
    text = path.read_text()
    assert text.count("# Agent decision log") == 1 and text.count("## RUN-") == 2


def test_concurrent_appends_never_interleave(tmp_path):
    path = tmp_path / "decision_log.md"
    log = DecisionLog(path)
    block = "## RUN-X\n" + "line\n" * 400

    threads = [threading.Thread(target=log._append, args=(block,)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    body = path.read_text().split("\n", 3)[-1]
    assert body.count("## RUN-X") == 8
    for chunk in body.split("## RUN-X\n")[1:]:
        assert chunk == "line\n" * 400


# ------------------------------------------------------------------------------ settings ---


def test_settings_validation():
    s = make_settings()
    assert (s.agent_history_turn_limit, s.agent_history_verbatim_turns, s.agent_context_budget_tokens,
            s.agent_tool_budget_share, s.agent_decision_log_path) == (5, 2, 64_000, 0.2, None)
    with pytest.raises(ValueError):
        make_settings(agent_history_verbatim_turns=0)
    with pytest.raises(ValueError):
        make_settings(agent_history_verbatim_turns=5)
    with pytest.raises(ValueError):
        make_settings(agent_tool_budget_share=0)
