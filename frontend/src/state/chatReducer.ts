import { generateTitle } from "../lib/title";
import type { Citation, Conversation, ConversationId, MessageId, Turn, TurnId } from "../types";

export interface ChatState {
  conversations: Conversation[];
  /** null = the "new chat" screen; the conversation is created on the first send. */
  activeConversationId: ConversationId | null;
}

export type ChatAction =
  | { type: "conversation/select"; conversationId: ConversationId | null }
  | { type: "conversation/delete"; conversationId: ConversationId }
  /** Appends a turn; creates the conversation (titled from this question) if it doesn't exist. */
  | { type: "turn/start"; conversationId: ConversationId; turn: Turn; now: string }
  | {
      type: "turn/resolve";
      conversationId: ConversationId;
      turnId: TurnId;
      content: string;
      citations: Citation[];
      /** Server-assigned AI message ID, when the backend provides one. */
      messageId?: MessageId;
      now: string;
    }
  | { type: "turn/fail"; conversationId: ConversationId; turnId: TurnId; error: string; now: string }
  | { type: "turn/stop"; conversationId: ConversationId; turnId: TurnId; now: string }
  /** Resets a stopped/failed AI response to pending under a fresh message ID. */
  | { type: "turn/retry"; conversationId: ConversationId; turnId: TurnId; aiMessageId: MessageId; now: string };

export const emptyState: ChatState = { conversations: [], activeConversationId: null };

function updateTurn(
  state: ChatState,
  conversationId: ConversationId,
  turnId: TurnId,
  now: string,
  fn: (turn: Turn) => Turn | null,
): ChatState {
  let changed = false;
  const conversations = state.conversations.map((c) => {
    if (c.conversationId !== conversationId) return c;
    const turns = c.turns.map((t) => {
      if (t.turnId !== turnId) return t;
      const next = fn(t);
      if (!next) return t;
      changed = true;
      return next;
    });
    return changed ? { ...c, turns, updatedAt: now } : c;
  });
  return changed ? { ...state, conversations } : state;
}

export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case "conversation/select":
      return { ...state, activeConversationId: action.conversationId };

    case "conversation/delete":
      return {
        conversations: state.conversations.filter((c) => c.conversationId !== action.conversationId),
        activeConversationId:
          state.activeConversationId === action.conversationId ? null : state.activeConversationId,
      };

    case "turn/start": {
      const existing = state.conversations.find((c) => c.conversationId === action.conversationId);
      if (!existing) {
        const created: Conversation = {
          conversationId: action.conversationId,
          title: generateTitle(action.turn.human.content),
          createdAt: action.now,
          updatedAt: action.now,
          turns: [action.turn],
        };
        return { conversations: [created, ...state.conversations], activeConversationId: action.conversationId };
      }
      return {
        ...state,
        conversations: state.conversations.map((c) =>
          c === existing ? { ...c, turns: [...c.turns, action.turn], updatedAt: action.now } : c,
        ),
      };
    }

    // Late results are dropped unless the response is still pending: a reply that lands after the
    // customer pressed Stop, or after a retry superseded it, must not overwrite the turn.
    case "turn/resolve":
      return updateTurn(state, action.conversationId, action.turnId, action.now, (t) =>
        t.ai.status !== "pending"
          ? null
          : {
              ...t,
              ai: {
                ...t.ai,
                messageId: action.messageId ?? t.ai.messageId,
                content: action.content,
                citations: action.citations,
                status: "complete",
                createdAt: action.now,
                error: undefined,
              },
            },
      );

    case "turn/fail":
      return updateTurn(state, action.conversationId, action.turnId, action.now, (t) =>
        t.ai.status !== "pending" ? null : { ...t, ai: { ...t.ai, status: "error", error: action.error } },
      );

    case "turn/stop":
      return updateTurn(state, action.conversationId, action.turnId, action.now, (t) =>
        t.ai.status !== "pending" ? null : { ...t, ai: { ...t.ai, status: "stopped" } },
      );

    case "turn/retry":
      return updateTurn(state, action.conversationId, action.turnId, action.now, (t) =>
        t.ai.status !== "stopped" && t.ai.status !== "error"
          ? null
          : {
              ...t,
              ai: {
                messageId: action.aiMessageId,
                role: "ai",
                content: "",
                createdAt: action.now,
                status: "pending",
              },
            },
      );
  }
}

/** Conversations most-recently-active first, as the sidebar lists them. */
export function sortedConversations(state: ChatState): Conversation[] {
  return [...state.conversations].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
}

export function activeConversation(state: ChatState): Conversation | null {
  return state.conversations.find((c) => c.conversationId === state.activeConversationId) ?? null;
}
