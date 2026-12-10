"""Harness round 2 end-to-end (docs/AGENT_HARNESS_PLAN.md): history compression across a real
conversation, tool-result compaction inside the loop, and the decision log."""

from __future__ import annotations

import pytest

from app.harness.context.tokens import estimate_tokens
from app.harness.decision_log import DecisionLog
from app.harness.gateway import LLMError
from tests.conftest import say, scalar, tool_call

pytestmark = pytest.mark.db


async def chat(client, auth, message: str, session_id: str, cid: int = 1):
    r = await client.post("/agent/chat", headers=auth.customer(cid),
                          json={"customer_id": f"CUST{1000 + cid}", "message": message, "session_id": session_id})
    assert r.status_code == 200, r.text
    return r.json()


async def converse(app, client, auth, llm, session_id: str, n: int) -> list[dict]:
    out = []
    for i in range(1, n + 1):
        llm.script.append(say(f"Answer number {i}."))
        out.append(await chat(client, auth, f"Question number {i} about my account", session_id))
        await app.state.container.agent.drain()
    return out


async def steps(client, auth, run_id: str) -> list[dict]:
    return (await client.get(f"/agent/runs/{run_id}/steps", headers=auth.customer(1))).json()


def history_step(run_steps: list[dict]) -> dict:
    return next(s for s in run_steps if s["name"] == "history_context")


async def test_turn_seven_gets_a_summary_of_turns_one_to_four_plus_the_last_two_verbatim(app, client, auth, llm, db):
    llm.reset()
    runs = await converse(app, client, auth, llm, "SESSION1801", 6)
    # Turns 1-6: everything verbatim, and no summary until turn 6 has completed.
    assert history_step(await steps(client, auth, runs[5]["run_id"]))["data"]["mode"] == "verbatim"
    assert len(llm.calls[5]["messages"]) == 2 * 5 + 2  # five prior turns + current message + run context
    assert [c["purpose"] for c in llm.summary_calls] == ["summarize_history"]
    first = llm.summary_calls[0]
    assert first["model"] == "claude-sonnet-5-5" and first["tools"] is None  # the selected model, no tools
    assert "Question number 4" in first["content"] and "Question number 5" not in first["content"]
    assert await scalar(db, "SELECT summary_turns FROM agent_sessions WHERE session_id='SESSION1801'") == 4
    run6 = f"SELECT {{}} FROM agent_runs WHERE run_id='{runs[5]['run_id']}'"
    assert await scalar(db, run6.format("llm_calls")) == 2  # answer + post-run summary, both counted on the run
    assert await scalar(db, run6.format("output_tokens")) == 40 + 30

    # Turn 7: summary of 1-4 in the run context + turns 5-6 verbatim + the current message.
    seven = (await converse_one(app, client, auth, llm, "SESSION1801", 7))
    sent = llm.calls[-1]["messages"]
    texts = [m["content"] for m in sent]
    assert texts[:4] == ["Question number 5 about my account", "Answer number 5.",
                         "Question number 6 about my account", "Answer number 6."]
    assert texts[4] == "Question number 7 about my account"
    assert sent[5]["role"] == "context" and "SUMMARY 1 (summarize_history)" in sent[5]["content"]
    assert not any("Question number 1 " in t for t in texts[:5])
    h = history_step(await steps(client, auth, seven["run_id"]))
    assert h["data"]["mode"] == "summary" and h["data"]["prior_turns"] == 6 and h["data"]["summary_included"]

    # After turn 7 the summary rolls forward by exactly one turn, merging the previous summary.
    second = llm.summary_calls[1]
    assert "SUMMARY 1" in second["content"] and "Question number 5" in second["content"]
    assert "Question number 6" not in second["content"]
    assert await scalar(db, "SELECT summary_turns FROM agent_sessions WHERE session_id='SESSION1801'") == 5
    rolled = [s for s in await steps(client, auth, seven["run_id"]) if s["name"] == "history_summary_rolled"]
    assert rolled and rolled[0]["status"] == "success"


async def converse_one(app, client, auth, llm, session_id: str, i: int) -> dict:
    llm.script.append(say(f"Answer number {i}."))
    d = await chat(client, auth, f"Question number {i} about my account", session_id)
    await app.state.container.agent.drain()
    return d


async def test_failed_background_summary_falls_back_to_truncation(app, client, auth, llm, db):
    llm.reset()
    llm.summary_error = LLMError("down", code="LLM_TIMEOUT")
    runs = await converse(app, client, auth, llm, "SESSION1802", 7)
    failed = [s for s in await steps(client, auth, runs[5]["run_id"]) if s["name"] == "history_summary_failed"]
    assert failed and failed[0]["status"] == "error"
    h = history_step(await steps(client, auth, runs[6]["run_id"]))
    assert h["data"]["mode"] == "truncated" and h["data"]["dropped_turns"] == 3 and h["data"]["verbatim_turns"] == 3
    texts = [m["content"] for m in llm.calls[-1]["messages"]]
    assert texts[0] == "Question number 4 about my account" and runs[6]["status"] == "completed"
    assert await scalar(db, "SELECT history_summary FROM agent_sessions WHERE session_id='SESSION1802'") is None


async def test_a_backlog_beyond_the_message_cap_is_summarized_in_order_not_skipped(app, client, auth, llm, db):
    # Rolls fail after turns 6-14, leaving 14 unsummarized turns (28 messages, above AGENT_HISTORY_MESSAGES = 20).
    llm.reset()
    llm.summary_error = LLMError("down", code="LLM_TIMEOUT")
    await converse(app, client, auth, llm, "SESSION1806", 14)
    assert await scalar(db, "SELECT history_summary FROM agent_sessions WHERE session_id='SESSION1806'") is None
    failed_calls = len(llm.summary_calls)

    # The provider recovers: the roll after turn 15 folds turns 1-13 oldest first, in two batches.
    llm.summary_error = None
    await converse_one(app, client, auth, llm, "SESSION1806", 15)
    recovered = llm.summary_calls[failed_calls:]
    assert len(recovered) == 2
    assert "Question number 1 about" in recovered[0]["content"]
    assert "Question number 9 about" in recovered[0]["content"]
    assert "Question number 10 about" not in recovered[0]["content"]
    assert "Question number 10 about" in recovered[1]["content"]
    assert "Question number 13 about" in recovered[1]["content"]
    assert "Question number 14 about" not in recovered[1]["content"]
    assert "SUMMARY" in recovered[1]["content"]  # the second batch extends the first summary
    assert await scalar(db, "SELECT summary_turns FROM agent_sessions WHERE session_id='SESSION1806'") == 13


async def test_a_truncated_summary_is_never_stored(app, client, auth, llm, db):
    llm.reset()
    llm.summary_stop_reason = "max_tokens"
    runs = await converse(app, client, auth, llm, "SESSION1805", 6)
    failed = [s for s in await steps(client, auth, runs[5]["run_id"]) if s["name"] == "history_summary_failed"]
    assert failed and "SUMMARY_TRUNCATED" in failed[0]["summary"]
    assert await scalar(db, "SELECT history_summary FROM agent_sessions WHERE session_id='SESSION1805'") is None


async def test_tool_results_are_compacted_inside_the_loop(app, client, auth, llm, monkeypatch):
    s = app.state.container.settings
    defs = estimate_tokens(app.state.container.agent.tools_schema)
    # Room for the definitions plus ~300 tokens: the first two results fit, the get_order result does not.
    monkeypatch.setattr(s, "agent_context_budget_tokens", int((defs + 300) / s.agent_tool_budget_share))
    llm.reset(*[tool_call("find_orders", page=1, status="any"), tool_call("find_orders", page=2, status="any"),
                tool_call("get_order", order_number="ORD-100001", include=[]),
                say("Here is a summary of your orders.")])
    d = await chat(client, auth, "list everything about my orders", "SESSION1803")
    assert d["stop_reason"] == "completed" and d["iterations"] == 4 and len(llm.calls) == 4
    compacted = [x for x in await steps(client, auth, d["run_id"]) if x["name"] == "tool_results_compacted"]
    assert compacted, "expected at least one compaction"
    assert d["usage"]["llm_calls"] == 4 + len(llm.summary_calls)  # summaries are real calls, not iterations
    last = llm.calls[-1]["messages"]
    assert any(m.get("digest") for m in last)
    tool_msgs = [m for m in last if m["role"] == "tool"]
    assert '"compacted":true' in tool_msgs[0]["results"][0]["content"]
    assert '"compacted":true' not in tool_msgs[-1]["results"][0]["content"]  # latest results untouched


async def test_every_run_appends_a_redacted_decision_log_entry(app, client, auth, llm, tmp_path, monkeypatch):
    path = tmp_path / "decision_log.md"
    monkeypatch.setattr(app.state.container.agent, "decision_log", DecisionLog(path))
    llm.reset(tool_call("get_order", order_number="ORD-100001", include=[]), say("Your order has been delivered."))
    d = await chat(client, auth, "Where is ORD-100001? Email me at jordan.lee@example.com", "SESSION1804")
    text = path.read_text()
    assert text.startswith("# Agent decision log")
    assert f"-{d['run_id'].replace('-', '')[:6]} · " in text  # RUN-<date>-<run id prefix>
    assert "· order_tracking" in text and "SESSION1804" in text and "model: scripted" in text  # what actually ran
    for name in ("input_guardrails", "label_intent", "history_context", "iteration_1", "tool_selection", "get_order",
                 "final_response"):
        assert f"| {name} |" in text, name
    assert "jordan.lee@example.com" not in text
    assert "tool=get_order, order.order_number=ORD-100001, order.status=delivered" in text
    assert "stop_reason: completed · iterations: 2" in text
