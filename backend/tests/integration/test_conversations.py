"""Conversation APIs and the SSE chat stream: what the chat frontend calls.

The agent itself is exercised in test_agent.py; here it runs on the scripted model only to produce turns.
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
import sqlalchemy as sa

from app.core.errors import ConflictError
from app.schemas.agent import ChatRequest, StreamAccepted
from app.services.chat_stream import stream_turn
from tests.conftest import say, scalar, tool_call

pytestmark = pytest.mark.db


def parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.split("\n\n"):
        lines = [ln for ln in block.splitlines() if ln and not ln.startswith(":")]
        if not lines:
            continue
        name = next(ln[7:] for ln in lines if ln.startswith("event: "))
        data = "\n".join(ln[6:] for ln in lines if ln.startswith("data: "))
        events.append((name, json.loads(data)))
    return events


async def stream(client, auth, cid: int, message: str, session_id: str | None, **extra):
    body = {"customer_id": "me", "message": message, **extra}
    if session_id:
        body["session_id"] = session_id
    return await client.post("/agent/chat/stream", headers=auth.customer(cid), json=body)


def sid() -> str:
    return str(uuid.uuid4())


# ------------------------------------------------------------------------------ conversations


async def test_create_is_idempotent_and_owned(client, auth):
    cid = sid()
    r = await client.post("/agent/sessions", headers=auth.customer(1), json={"session_id": cid})
    assert r.status_code == 201, r.text
    assert r.json() | {"created_at": None, "last_activity_at": None} == {
        "session_id": cid, "title": "New conversation", "status": "active", "message_count": 0, "busy": False,
        "created_at": None, "last_activity_at": None}
    assert (await client.post("/agent/sessions", headers=auth.customer(1), json={"session_id": cid})).status_code == 200
    other = await client.post("/agent/sessions", headers=auth.customer(2), json={"session_id": cid})
    assert other.status_code == 409 and other.json()["error"]["code"] == "SESSION_ID_UNAVAILABLE"
    generated = (await client.post("/agent/sessions", headers=auth.customer(1), json={})).json()
    assert generated["session_id"].startswith("S")
    staff = await client.post("/agent/sessions", headers=auth.staff(3), json={})
    assert staff.status_code == 403
    bad = await client.post("/agent/sessions", headers=auth.customer(1), json={"session_id": "no spaces!"})
    assert bad.status_code == 422


async def test_list_is_per_customer_newest_first_with_derived_titles(client, auth, llm):
    first, second = sid(), sid()
    llm.reset(say("Sure."))
    assert (await stream(client, auth, 4, "Hi there, where is my order?", first)).status_code == 200
    await client.post("/agent/sessions", headers=auth.customer(4), json={"session_id": second})
    await client.post("/agent/sessions", headers=auth.customer(5), json={"session_id": sid()})

    page = (await client.get("/agent/sessions", headers=auth.customer(4))).json()
    ids = [c["session_id"] for c in page["items"]]
    assert ids[:2] == [second, first] and page["total"] == len(ids)
    by_id = {c["session_id"]: c for c in page["items"]}
    assert by_id[first]["title"] == "Where is my order" and by_id[first]["message_count"] == 2
    assert by_id[second]["title"] == "New conversation"
    assert all(c["session_id"] not in ids for c in
               (await client.get("/agent/sessions", headers=auth.customer(5))).json()["items"])
    session = (await client.get(f"/agent/sessions/{first}", headers=auth.customer(4))).json()
    assert session["title"] == "Where is my order"
    paged = (await client.get("/agent/sessions?page=1&page_size=1", headers=auth.customer(4))).json()
    assert len(paged["items"]) == 1 and paged["has_next"] is True


async def test_delete_hides_the_conversation_but_keeps_it_for_staff(app, client, auth, llm):
    cid = sid()
    llm.reset(say("Happy to help."))
    await stream(client, auth, 1, "hello", cid)
    assert (await client.delete(f"/agent/sessions/{cid}", headers=auth.customer(2))).status_code == 404
    assert (await client.delete(f"/agent/sessions/{cid}", headers=auth.customer(1))).status_code == 204

    listed = (await client.get("/agent/sessions", headers=auth.customer(1))).json()["items"]
    assert cid not in [c["session_id"] for c in listed]
    assert (await client.get(f"/agent/sessions/{cid}/messages", headers=auth.customer(1))).status_code == 404
    assert (await client.get(f"/agent/sessions/{cid}/messages", headers=auth.staff(3))).status_code == 200
    assert (await stream(client, auth, 1, "again", cid)).status_code == 404
    chat = await client.post("/agent/chat", headers=auth.customer(1),
                             json={"customer_id": "me", "session_id": cid, "message": "again"})
    assert chat.status_code == 404
    reuse = await client.post("/agent/sessions", headers=auth.customer(1), json={"session_id": cid})
    assert reuse.status_code == 409
    assert (await client.delete(f"/agent/sessions/{cid}", headers=auth.customer(1))).status_code == 404
    assert await scalar(app.state.container.engine,
                        "SELECT count(*) FROM agent_messages WHERE session_id = :s", s=cid) == 2


# ------------------------------------------------------------------------------ streaming


async def test_stream_emits_accepted_message_done_with_stored_ids(client, auth, llm):
    cid = sid()
    llm.reset(tool_call("search_policies", query="refund window"),
              say("You have 30 days from delivery to request a refund."))
    r = await stream(client, auth, 1, "How long do I have to get a refund?", cid)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    assert [e for e, _ in events] == ["accepted", "message", "done"]
    accepted, message, done = (d for _, d in events)
    assert accepted == {"session_id": cid, "model": "claude-sonnet-5-5"}
    assert message["reply"].startswith("You have 30 days") and message["session_id"] == cid
    assert message["citations"] and all(c["title"] for c in message["citations"])
    assert done["run_id"] == message["run_id"]

    history = (await client.get(f"/agent/sessions/{cid}/messages", headers=auth.customer(1))).json()["items"]
    assert [m["role"] for m in history] == ["user", "assistant"]
    assert history[0]["message_id"] == message["user_message_id"]
    assert history[1]["message_id"] == message["message_id"]
    # Citations survive a reload, with their titles resolved from the knowledge base.
    assert history[1]["citations"] == message["citations"] and history[0]["citations"] == []


async def test_stream_without_session_id_returns_the_assigned_one(client, auth, llm):
    llm.reset(say("Hello!"))
    events = parse_sse((await stream(client, auth, 2, "hi", None)).text)
    assert events[0][1]["session_id"] is None
    new_id = events[1][1]["session_id"]
    assert new_id.startswith("S") and events[2][1]["session_id"] == new_id


async def test_stream_preflight_failures_are_json_errors(app, client, auth, llm):
    cid = sid()
    await client.post("/agent/sessions", headers=auth.customer(1), json={"session_id": cid})
    unknown = await stream(client, auth, 1, "hi", cid, model="not-a-model")
    assert unknown.status_code == 422 and unknown.json()["error"]["code"] == "MODEL_NOT_AVAILABLE"
    mismatch = await client.post("/agent/chat/stream", headers=auth.customer(1),
                                 json={"customer_id": "CUST1002", "message": "hi"})
    assert mismatch.status_code == 403
    assert (await stream(client, auth, 2, "hi", cid)).status_code == 404
    assert (await client.post("/agent/chat/stream", json={"customer_id": "me", "message": "hi"})).status_code == 401
    empty = await stream(client, auth, 1, "", cid)
    assert empty.status_code == 422

    engine = app.state.container.engine
    async with engine.begin() as conn:
        await conn.execute(sa.text("UPDATE agent_sessions SET active_run_id = :r, active_run_started_at = now() "
                                "WHERE session_id = :s"), {"r": uuid.uuid4(), "s": cid})
    busy = await stream(client, auth, 1, "hi", cid)
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "SESSION_BUSY"
    listed = {c["session_id"]: c for c in (await client.get("/agent/sessions", headers=auth.customer(1))).json()["items"]}
    assert listed[cid]["busy"] is True
    assert (await client.delete(f"/agent/sessions/{cid}", headers=auth.customer(1))).status_code == 409


async def test_stream_reports_llm_unavailable_before_opening(app, client, auth, monkeypatch):
    llm = app.state.container.llm
    monkeypatch.setattr(type(llm), "available", property(lambda self: False))
    monkeypatch.setattr(type(llm), "unavailable_reason", property(lambda self: "no API key"), raising=False)
    r = await stream(client, auth, 1, "hi", sid())
    assert r.status_code == 503 and r.json()["error"]["code"] == "AGENT_UNAVAILABLE"


async def test_run_failure_after_open_is_an_error_event(app, client, auth, monkeypatch):
    async def boom(principal, body):
        raise ConflictError("The assistant is still answering your previous message.", code="SESSION_BUSY")

    monkeypatch.setattr(app.state.container.agent, "chat", boom)
    events = parse_sse((await stream(client, auth, 1, "hi", sid())).text)
    assert [e for e, _ in events] == ["accepted", "error"]
    assert events[1][1]["status"] == 409 and events[1][1]["code"] == "SESSION_BUSY"
    assert events[1][1]["request_id"]

    async def crash(principal, body):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(app.state.container.agent, "chat", crash)
    text = (await stream(client, auth, 1, "hi", sid())).text
    assert "secret internals" not in text and parse_sse(text)[1][1]["code"] == "INTERNAL_ERROR"


async def test_keepalive_comments_while_the_agent_works(app, db):
    async def slow():
        await asyncio.sleep(0.25)
        raise ConflictError("x", code="SESSION_BUSY")

    chunks = [c async for c in stream_turn(slow, accepted=StreamAccepted(session_id=None, model=None),
                                            session_factory=app.state.container.session_factory, keepalive_s=0.05)]
    assert chunks[0].startswith("event: accepted") and ": keep-alive\n\n" in chunks
    assert chunks[-1].startswith("event: error")


async def test_disconnect_cancels_the_run_and_frees_the_conversation(app, client, auth, llm, monkeypatch):
    """Stop in the UI closes the stream; the next message must not hit SESSION_BUSY."""
    container = app.state.container
    cid = sid()
    started = asyncio.Event()

    async def slow(**kwargs):
        started.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(llm, "complete", slow)
    principal = container.tokens.decode(container.tokens.issue_customer_token(1)[0])
    body = ChatRequest(customer_id="me", session_id=cid, message="where is my order?")
    events = stream_turn(lambda: container.agent.chat(principal, body),
                         accepted=StreamAccepted(session_id=cid, model=None),
                         session_factory=container.session_factory, keepalive_s=0.05)
    assert (await anext(events)).startswith("event: accepted")
    pending = asyncio.ensure_future(anext(events))
    await asyncio.wait_for(started.wait(), 5)
    pending.cancel()  # what Starlette does to the response task when the client goes away
    with pytest.raises((asyncio.CancelledError, StopAsyncIteration)):
        await pending
    await events.aclose()

    for _ in range(50):
        if await scalar(container.engine, "SELECT active_run_id FROM agent_sessions WHERE session_id = :s",
                        s=cid) is None:
            break
        await asyncio.sleep(0.1)
    assert await scalar(container.engine, "SELECT active_run_id FROM agent_sessions WHERE session_id = :s",
                        s=cid) is None
    assert await scalar(container.engine, "SELECT status FROM agent_runs WHERE session_id = :s", s=cid) == "failed"
    assert await scalar(container.engine, "SELECT error_code FROM agent_runs WHERE session_id = :s",
                        s=cid) == "CLIENT_CANCELLED"
    assert await scalar(container.engine, "SELECT s.name FROM agent_run_steps s JOIN agent_runs r USING (run_id) "
                        "WHERE r.session_id = :s AND s.step_type = 'error'", s=cid) == "run_cancelled"

    monkeypatch.undo()
    llm.reset(say("It's on its way."))
    events = parse_sse((await stream(client, auth, 1, "where is my order?", cid)).text)
    assert [e for e, _ in events] == ["accepted", "message", "done"]


# ------------------------------------------------------------------------------ auth/me


async def test_me_returns_the_signed_in_customer(client, auth):
    me = await client.get("/auth/me", headers=auth.customer(1))
    assert me.status_code == 200 and me.json()["customer_id"] == "CUST1001"
    assert me.json()["email"] and me.json()["first_name"]
    assert (await client.get("/auth/me", headers=auth.staff(3))).status_code == 403
    assert (await client.get("/auth/me")).status_code == 401


async def test_delete_withdraws_actions_awaiting_confirmation(client, auth, llm):
    cid = sid()
    llm.reset(tool_call("propose_refund", order_number="ORD-100001", reason="change_of_mind"),
              say("I can refund ORD-100001. Shall I go ahead?"))
    message = parse_sse((await stream(client, auth, 1, "Refund ORD-100001 please", cid)).text)[1][1]
    action = message["requires_confirmation"]
    assert action, message
    assert (await client.delete(f"/agent/sessions/{cid}", headers=auth.customer(1))).status_code == 204
    actions = (await client.get(f"/agent/sessions/{cid}/actions", headers=auth.staff(3))).json()
    assert [a["status"] for a in actions] == ["superseded"]
    confirm = await client.post(action["confirm_url"].removeprefix("/api/v1"), headers=auth.customer(1))
    assert confirm.status_code == 409 and confirm.json()["error"]["code"] == "ACTION_NOT_PENDING"


async def test_conversation_management_does_not_spend_the_chat_rate_limit(app, client, auth):
    s = app.state.container.settings
    s.rate_limit_enabled, original = True, s.rate_limit_chat_per_minute
    s.rate_limit_chat_per_minute = 1
    try:
        codes = [(await client.post("/agent/sessions", headers=auth.customer(3), json={})).status_code
                 for _ in range(3)]
    finally:
        s.rate_limit_enabled, s.rate_limit_chat_per_minute = False, original
    assert codes == [201, 201, 201]
