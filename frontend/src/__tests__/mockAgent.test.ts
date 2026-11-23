import { describe, expect, it } from "vitest";
import { mockAgentReply } from "../api/mockAgent";
import { MOCK_CUSTOMER } from "../api/mockData";
import type { ContextMessage } from "../lib/context";

const ask = (q: string, history: ContextMessage[] = []) => mockAgentReply(q, history, MOCK_CUSTOMER);
const ids = (r: ReturnType<typeof ask>) => r.citations.map((c) => c.policyId);

describe("mockAgentReply", () => {
  it("uses earlier turns to resolve the order a follow-up is about", () => {
    const history: ContextMessage[] = [
      { role: "user", content: "Where is ORD-100001?", messageId: "1" },
      { role: "assistant", content: ask("Where is ORD-100001?").reply, messageId: "2" },
    ];
    const r = ask("Can I return it?", history);
    expect(r.reply).toContain("ORD-100001");
    expect(ids(r)).toContain("REF-001");
  });

  it("asks which order when none is known, then completes the original request", () => {
    const first = ask("I want to return something");
    expect(first.reply).toMatch(/which order is it about\?/i);
    const history: ContextMessage[] = [
      { role: "user", content: "I want to return something", messageId: "1" },
      { role: "assistant", content: first.reply, messageId: "2" },
    ];
    const r = ask("ORD-100001", history);
    expect(r.reply).toContain("Shall I go ahead");
  });

  it("never claims an action ran when the customer confirms", () => {
    const history: ContextMessage[] = [
      { role: "user", content: "Return my dress", messageId: "1" },
      { role: "assistant", content: ask("Return my dress").reply, messageId: "2" },
    ];
    expect(ask("yes please", history).reply).toMatch(/nothing has been submitted/i);
  });

  it("applies the one-refund-per-order rule", () => {
    expect(ids(ask("I want a refund for ORD-100007"))).toEqual(["REF-003"]);
  });

  it("does not reveal orders that are not on the account", () => {
    expect(ask("Where is ORD-999999?").reply).toMatch(/couldn't find/i);
  });
});
