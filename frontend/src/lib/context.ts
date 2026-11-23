import type { Conversation, MessageId, TurnId } from "../types";

/** One prior message as the agent will receive it. Roles use the LLM convention. */
export interface ContextMessage {
  role: "user" | "assistant";
  content: string;
  messageId: MessageId;
}

export interface AgentContext {
  conversationId: string;
  history: ContextMessage[];
}

/**
 * Build the conversation context to send with a new message.
 *
 * Includes every *completed* turn before `beforeTurnId`, in order, as user/assistant pairs. Turns that
 * were stopped, failed or are still pending are left out entirely, so the history never holds a
 * question without its answer. `maxTurns` keeps only the most recent N turns, for when the agent
 * layer sets a context budget (Phase 3).
 */
export function buildAgentContext(
  conversation: Conversation,
  options: { beforeTurnId?: TurnId; maxTurns?: number } = {},
): AgentContext {
  const { beforeTurnId, maxTurns } = options;
  const end = beforeTurnId
    ? conversation.turns.findIndex((t) => t.turnId === beforeTurnId)
    : conversation.turns.length;
  const prior = conversation.turns.slice(0, end === -1 ? conversation.turns.length : end);

  let completed = prior.filter((t) => t.ai.status === "complete");
  if (maxTurns !== undefined) completed = completed.slice(Math.max(0, completed.length - maxTurns));

  return {
    conversationId: conversation.conversationId,
    history: completed.flatMap((t) => [
      { role: "user" as const, content: t.human.content, messageId: t.human.messageId },
      { role: "assistant" as const, content: t.ai.content, messageId: t.ai.messageId },
    ]),
  };
}
