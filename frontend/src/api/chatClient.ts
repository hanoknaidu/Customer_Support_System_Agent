import type { AgentContext } from "../lib/context";
import type { Citation, Customer, MessageId } from "../types";

/**
 * The one seam between the UI and the agent. Phase 1 ships MockChatClient; Phase 2 adds an HTTP
 * client for `POST /api/v1/agent/chat` behind this same interface, so no component changes.
 *
 * Wire mapping for Phase 2 (backend/app/schemas/agent.py → ChatRequest / ChatResponse):
 *   customer.customerId  → customer_id
 *   conversationId       → session_id
 *   message              → message
 *   context.history      → not sent today: the backend rebuilds history from session_id. Kept on
 *                          the request so the Phase 3 harness can take client-held context if needed.
 *   response.reply       ← reply
 *   response.citations   ← citations[] {policy_id, title}
 *   response.messageId   ← the assistant message_id, once the chat response carries it
 */
export interface SendMessageRequest {
  customer: Customer;
  conversationId: string;
  humanMessageId: MessageId;
  message: string;
  context: AgentContext;
  signal?: AbortSignal;
}

export interface SendMessageResponse {
  reply: string;
  citations: Citation[];
  messageId?: MessageId;
}

export interface ChatClient {
  sendMessage(request: SendMessageRequest): Promise<SendMessageResponse>;
}

/** Thrown when the request was aborted by the customer (Stop). Not shown as an error. */
export class RequestAbortedError extends Error {
  constructor() {
    super("Request aborted");
    this.name = "RequestAbortedError";
  }
}

/** Matches the backend's 4000-character limit on ChatRequest.message. */
export const MAX_MESSAGE_LENGTH = 4000;
