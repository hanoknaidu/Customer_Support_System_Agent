import { describe, expect, it } from "vitest";
import { buildAgentContext } from "../lib/context";
import { activeConversation, chatReducer, emptyState, sortedConversations, type ChatState } from "../state/chatReducer";
import type { Turn } from "../types";

const T0 = "2026-11-20T10:00:00.000Z";
const T1 = "2026-11-20T10:01:00.000Z";
const T2 = "2026-11-20T10:02:00.000Z";

function turn(id: string, question: string): Turn {
  return {
    turnId: `turn-${id}`,
    human: { messageId: `h-${id}`, role: "human", content: question, createdAt: T0, status: "complete" },
    ai: { messageId: `a-${id}`, role: "ai", content: "", createdAt: T0, status: "pending" },
  };
}

function start(state: ChatState, conversationId: string, t: Turn, now = T0) {
  return chatReducer(state, { type: "turn/start", conversationId, turn: t, now });
}

function resolve(state: ChatState, conversationId: string, turnId: string, content: string, now = T1) {
  return chatReducer(state, { type: "turn/resolve", conversationId, turnId, content, citations: [], now });
}

describe("chatReducer", () => {
  it("creates the conversation on the first turn, titled from the question, and selects it", () => {
    const s = start(emptyState, "conv-1", turn("1", "where is my refund for ORD-100007?"));
    expect(s.conversations).toHaveLength(1);
    expect(s.activeConversationId).toBe("conv-1");
    expect(s.conversations[0].title).toBe("Where is my refund for ORD-100007");
    expect(s.conversations[0].turns[0].ai.status).toBe("pending");
  });

  it("keeps turns in order and does not retitle on later turns", () => {
    let s = start(emptyState, "c", turn("1", "First question"));
    s = resolve(s, "c", "turn-1", "Answer one");
    s = start(s, "c", turn("2", "Second question"), T2);
    const c = activeConversation(s)!;
    expect(c.title).toBe("First question");
    expect(c.turns.map((t) => t.turnId)).toEqual(["turn-1", "turn-2"]);
    expect(c.updatedAt).toBe(T2);
  });

  it("every message in a turn has its own ID", () => {
    const s = start(emptyState, "c", turn("1", "Q"));
    const t = s.conversations[0].turns[0];
    expect(t.human.messageId).not.toBe(t.ai.messageId);
  });

  it("resolves a pending reply and adopts a server message ID when given", () => {
    let s = start(emptyState, "c", turn("1", "Q"));
    s = chatReducer(s, {
      type: "turn/resolve", conversationId: "c", turnId: "turn-1", content: "A",
      citations: [{ policyId: "REF-001", title: null }], messageId: "server-id", now: T1,
    });
    const ai = s.conversations[0].turns[0].ai;
    expect(ai).toMatchObject({ status: "complete", content: "A", messageId: "server-id" });
    expect(ai.citations).toHaveLength(1);
  });

  it("ignores a late reply after the customer pressed Stop", () => {
    let s = start(emptyState, "c", turn("1", "Q"));
    s = chatReducer(s, { type: "turn/stop", conversationId: "c", turnId: "turn-1", now: T1 });
    const stopped = s;
    s = resolve(s, "c", "turn-1", "late answer", T2);
    expect(s).toBe(stopped);
    expect(s.conversations[0].turns[0].ai.status).toBe("stopped");
  });

  it("retry resets a failed reply to pending under a new message ID", () => {
    let s = start(emptyState, "c", turn("1", "Q"));
    s = chatReducer(s, { type: "turn/fail", conversationId: "c", turnId: "turn-1", error: "down", now: T1 });
    expect(s.conversations[0].turns[0].ai).toMatchObject({ status: "error", error: "down" });
    s = chatReducer(s, { type: "turn/retry", conversationId: "c", turnId: "turn-1", aiMessageId: "a-1b", now: T2 });
    expect(s.conversations[0].turns[0].ai).toMatchObject({ status: "pending", messageId: "a-1b", content: "" });
    expect(s.conversations[0].turns[0].ai.error).toBeUndefined();
  });

  it("does not retry a completed reply", () => {
    let s = start(emptyState, "c", turn("1", "Q"));
    s = resolve(s, "c", "turn-1", "A");
    const done = s;
    s = chatReducer(s, { type: "turn/retry", conversationId: "c", turnId: "turn-1", aiMessageId: "x", now: T2 });
    expect(s).toBe(done);
  });

  it("deleting the active conversation returns to the new-chat screen", () => {
    let s = start(emptyState, "a", turn("1", "Q1"));
    s = start(s, "b", turn("2", "Q2"), T1);
    s = chatReducer(s, { type: "conversation/delete", conversationId: "b" });
    expect(s.activeConversationId).toBeNull();
    expect(s.conversations.map((c) => c.conversationId)).toEqual(["a"]);
  });

  it("sorts conversations by most recent activity", () => {
    let s = start(emptyState, "old", turn("1", "Q1"), T0);
    s = start(s, "new", turn("2", "Q2"), T1);
    s = resolve(s, "old", "turn-1", "A", T2); // activity on "old" moves it up
    expect(sortedConversations(s).map((c) => c.conversationId)).toEqual(["old", "new"]);
  });
});

describe("buildAgentContext", () => {
  it("passes earlier completed turns as ordered user/assistant pairs", () => {
    let s = start(emptyState, "c", turn("1", "Where is ORD-100001?"));
    s = resolve(s, "c", "turn-1", "Delivered 19 days ago.");
    s = start(s, "c", turn("2", "This one fails"));
    s = chatReducer(s, { type: "turn/fail", conversationId: "c", turnId: "turn-2", error: "x", now: T1 });
    s = start(s, "c", turn("3", "Can I return it?"));

    const ctx = buildAgentContext(activeConversation(s)!, { beforeTurnId: "turn-3" });
    expect(ctx.conversationId).toBe("c");
    expect(ctx.history).toEqual([
      { role: "user", content: "Where is ORD-100001?", messageId: "h-1" },
      { role: "assistant", content: "Delivered 19 days ago.", messageId: "a-1" },
    ]);
  });

  it("limits history to the most recent turns when asked", () => {
    let s = emptyState;
    for (const id of ["1", "2", "3"]) {
      s = start(s, "c", turn(id, `Q${id}`));
      s = resolve(s, "c", `turn-${id}`, `A${id}`);
    }
    const ctx = buildAgentContext(activeConversation(s)!, { maxTurns: 2 });
    expect(ctx.history.map((m) => m.content)).toEqual(["Q2", "A2", "Q3", "A3"]);
  });
});

describe("server-loaded conversations", () => {
  const summary = (id: string) => ({ conversationId: id, title: id, createdAt: T0, updatedAt: T0 });

  it("adds server conversations as summaries and keeps ones already in memory", () => {
    let s = start(emptyState, "local", turn("1", "Q"));
    s = chatReducer(s, { type: "conversations/load", summaries: [summary("local"), summary("server")] });
    expect(s.listStatus).toBe("ready");
    expect(s.conversations.map((c) => [c.conversationId, Boolean(c.needsTurns)])).toEqual([
      ["local", false],
      ["server", true],
    ]);
  });

  it("hydrates a summary once, and records a failed load", () => {
    let s = chatReducer(emptyState, { type: "conversations/load", summaries: [summary("c")] });
    s = chatReducer(s, { type: "conversation/hydrateFailed", conversationId: "c", error: "offline" });
    expect(s.conversations[0].loadError).toBe("offline");
    s = chatReducer(s, { type: "conversation/hydrate", conversationId: "c", turns: [turn("1", "Q")] });
    expect(s.conversations[0]).toMatchObject({ needsTurns: false, loadError: undefined });
    const again = chatReducer(s, { type: "conversation/hydrate", conversationId: "c", turns: [] });
    expect(again.conversations[0].turns).toHaveLength(1);
  });
});
