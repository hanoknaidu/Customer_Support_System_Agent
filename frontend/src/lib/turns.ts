import type { Turn } from "../types";

/** One stored message as GET /agent/sessions/{id}/messages returns it. */
export interface MessageOut {
  message_id: string;
  run_id: string | null;
  role: "user" | "assistant";
  content: string;
  created_at: string;
  citations?: { policy_id: string; title: string | null }[];
}

export const INTERRUPTED_ERROR = "This reply was interrupted before it finished.";

/**
 * Rebuild turns from the stored, chronological message list.
 *
 * Each customer message starts a turn; the assistant message right after it completes it. A customer
 * message with no reply (the customer pressed Stop, or the run failed) is dropped when the very next
 * customer message is the same text, because that was a retry of it; otherwise it becomes a turn whose
 * reply is marked interrupted, which the UI offers to retry.
 */
export function messagesToTurns(messages: MessageOut[]): Turn[] {
  const turns: Turn[] = [];
  for (let i = 0; i < messages.length; i++) {
    const m = messages[i];
    if (m.role !== "user") continue; // an assistant message without a question before it is not shown
    const next = messages[i + 1];
    const human = {
      messageId: m.message_id,
      role: "human" as const,
      content: m.content,
      createdAt: m.created_at,
      status: "complete" as const,
    };
    if (next?.role === "assistant") {
      turns.push({
        turnId: m.message_id,
        human,
        ai: {
          messageId: next.message_id,
          role: "ai",
          content: next.content,
          createdAt: next.created_at,
          status: "complete",
          citations: (next.citations ?? []).map((c) => ({ policyId: c.policy_id, title: c.title })),
        },
      });
      i++;
      continue;
    }
    if (next?.role === "user" && next.content === m.content) continue;
    turns.push({
      turnId: m.message_id,
      human,
      ai: {
        messageId: `${m.message_id}:reply`,
        role: "ai",
        content: "",
        createdAt: m.created_at,
        status: "error",
        error: INTERRUPTED_ERROR,
      },
    });
  }
  return turns;
}
