import { describe, expect, it } from "vitest";
import { INTERRUPTED_ERROR, loadState, saveState, STORAGE_KEY } from "../state/storage";
import type { ChatState } from "../state/chatReducer";

function memoryStorage() {
  const map = new Map<string, string>();
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => void map.set(k, v),
  };
}

const state: ChatState = {
  activeConversationId: "c",
  conversations: [
    {
      conversationId: "c", title: "Q", createdAt: "t", updatedAt: "t",
      turns: [{
        turnId: "t1",
        human: { messageId: "h", role: "human", content: "Q", createdAt: "t", status: "complete" },
        ai: { messageId: "a", role: "ai", content: "", createdAt: "t", status: "pending" },
      }],
    },
  ],
};

describe("storage", () => {
  it("round-trips state and marks replies interrupted by a reload as failed", () => {
    const store = memoryStorage();
    saveState(state, store);
    const loaded = loadState(store)!;
    expect(loaded.activeConversationId).toBe("c");
    expect(loaded.conversations[0].turns[0].ai).toMatchObject({ status: "error", error: INTERRUPTED_ERROR });
  });

  it("returns null for missing, corrupt or wrong-version data", () => {
    const store = memoryStorage();
    expect(loadState(store)).toBeNull();
    store.setItem(STORAGE_KEY, "{not json");
    expect(loadState(store)).toBeNull();
    store.setItem(STORAGE_KEY, JSON.stringify({ version: 99, conversations: [] }));
    expect(loadState(store)).toBeNull();
  });

  it("drops a stale active ID", () => {
    const store = memoryStorage();
    saveState({ ...state, activeConversationId: "gone" }, store);
    expect(loadState(store)!.activeConversationId).toBeNull();
  });
});
