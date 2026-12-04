import { buildAgentContext } from "../lib/context";
import { newConversationId, newMessageId, newTurnId } from "../lib/ids";
import { generateTitle } from "../lib/title";
import type { ChatState } from "../state/chatReducer";
import type { Conversation, Turn } from "../types";
import { mockAgentReply } from "./mockAgent";
import { MOCK_CUSTOMER } from "./mockData";

const MINUTE = 60_000;
const DAY = 24 * 60 * MINUTE;

/** Build a finished conversation by running the mock agent over a scripted list of questions. */
function scripted(questions: string[], startedAt: number): Conversation {
  const conversation: Conversation = {
    conversationId: newConversationId(),
    title: generateTitle(questions[0]),
    createdAt: new Date(startedAt).toISOString(),
    updatedAt: new Date(startedAt).toISOString(),
    turns: [],
  };
  questions.forEach((question, i) => {
    const askedAt = startedAt + i * 2 * MINUTE;
    const { reply, citations } = mockAgentReply(question, buildAgentContext(conversation).history, MOCK_CUSTOMER);
    const turn: Turn = {
      turnId: newTurnId(),
      human: {
        messageId: newMessageId(),
        role: "human",
        content: question,
        createdAt: new Date(askedAt).toISOString(),
        status: "complete",
      },
      ai: {
        messageId: newMessageId(),
        role: "ai",
        content: reply,
        citations,
        createdAt: new Date(askedAt + 4000).toISOString(),
        status: "complete",
      },
    };
    conversation.turns.push(turn);
    conversation.updatedAt = turn.ai.createdAt;
  });
  return conversation;
}

/** Mock history for the backend-free demo (VITE_USE_MOCK=true). */
export function seedState(now = Date.now()): ChatState {
  return {
    conversations: [
      scripted(["Where is my refund for ORD-100007?", "How long do refunds take?"], now - DAY - 3 * 60 * MINUTE),
      scripted(["What happens if my package arrives late?", "Can I change my delivery address?"], now - 4 * DAY),
    ],
    activeConversationId: null,
    listStatus: "ready",
  };
}
