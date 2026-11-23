import type { Conversation } from "../types";
import type { ChatState } from "./chatReducer";

export const STORAGE_KEY = "support-chat:v1";
const SCHEMA_VERSION = 1;

interface StoredState {
  version: number;
  conversations: Conversation[];
  activeConversationId: string | null;
}

export const INTERRUPTED_ERROR = "This reply was interrupted before it finished.";

/**
 * A reply that was pending when the page closed will never arrive, so it is marked as failed
 * (and offered for retry) instead of showing a spinner forever.
 */
export function reviveInterrupted(conversations: Conversation[]): Conversation[] {
  return conversations.map((c) =>
    c.turns.some((t) => t.ai.status === "pending")
      ? {
          ...c,
          turns: c.turns.map((t) =>
            t.ai.status === "pending" ? { ...t, ai: { ...t.ai, status: "error", error: INTERRUPTED_ERROR } } : t,
          ),
        }
      : c,
  );
}

function isStoredState(value: unknown): value is StoredState {
  if (!value || typeof value !== "object") return false;
  const v = value as Partial<StoredState>;
  return v.version === SCHEMA_VERSION && Array.isArray(v.conversations);
}

/** Returns null when nothing (valid) is stored, so the caller can seed mock data. */
export function loadState(storage: Pick<Storage, "getItem"> = localStorage): ChatState | null {
  try {
    const raw = storage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    if (!isStoredState(parsed)) return null;
    const conversations = reviveInterrupted(parsed.conversations);
    const active = conversations.some((c) => c.conversationId === parsed.activeConversationId)
      ? parsed.activeConversationId
      : null;
    return { conversations, activeConversationId: active };
  } catch {
    return null;
  }
}

export function saveState(state: ChatState, storage: Pick<Storage, "setItem"> = localStorage): void {
  const stored: StoredState = { version: SCHEMA_VERSION, ...state };
  try {
    storage.setItem(STORAGE_KEY, JSON.stringify(stored));
  } catch {
    // Quota exceeded or storage disabled (private mode): the session keeps working in memory.
  }
}
