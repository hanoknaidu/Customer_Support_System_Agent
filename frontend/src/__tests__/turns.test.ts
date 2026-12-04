import { describe, expect, it } from "vitest";
import { INTERRUPTED_ERROR, messagesToTurns, type MessageOut } from "../lib/turns";

let n = 0;
const msg = (role: MessageOut["role"], content: string, extra: Partial<MessageOut> = {}): MessageOut => ({
  message_id: `m${++n}`,
  run_id: null,
  role,
  content,
  created_at: `2026-12-03T10:00:0${n % 10}Z`,
  ...extra,
});

describe("messagesToTurns", () => {
  it("pairs each question with the reply after it, keeping server ids and citations", () => {
    const q = msg("user", "Where is my refund?");
    const a = msg("assistant", "It was issued.", { citations: [{ policy_id: "REF-004", title: "Refund timing" }] });
    const [turn] = messagesToTurns([q, a]);
    expect(turn.turnId).toBe(q.message_id);
    expect(turn.human).toMatchObject({ messageId: q.message_id, role: "human", content: "Where is my refund?" });
    expect(turn.ai).toMatchObject({
      messageId: a.message_id,
      status: "complete",
      citations: [{ policyId: "REF-004", title: "Refund timing" }],
    });
  });

  it("drops a stopped question that was retried with the same text", () => {
    const turns = messagesToTurns([msg("user", "Q"), msg("user", "Q"), msg("assistant", "A")]);
    expect(turns).toHaveLength(1);
    expect(turns[0].ai.content).toBe("A");
  });

  it("shows an unanswered question as interrupted so it can be retried", () => {
    const turns = messagesToTurns([msg("user", "First"), msg("user", "Second"), msg("assistant", "A2")]);
    expect(turns.map((t) => t.ai.status)).toEqual(["error", "complete"]);
    expect(turns[0].ai.error).toBe(INTERRUPTED_ERROR);
    expect(messagesToTurns([msg("user", "Last")])[0].ai.status).toBe("error");
  });
});
