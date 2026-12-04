/**
 * Conversation domain model.
 *
 * A Conversation is an ordered list of Turns. Every Turn pairs exactly one human message with
 * exactly one AI response, and each Message carries its own Message ID. The AI message exists from
 * the moment the turn starts (status "pending"), so a turn is never half-formed.
 *
 * IDs are shaped to drop straight into the backend contract (backend/app/schemas/agent.py):
 *   conversationId → session_id  (^[A-Za-z0-9_-]{6,64}$)
 *   messageId      → message_id  (UUID)
 */

export type ConversationId = string;
export type TurnId = string;
export type MessageId = string;

export type Role = "human" | "ai";

/** pending: awaiting the agent. stopped: the customer cancelled. error: the request failed. */
export type MessageStatus = "complete" | "pending" | "stopped" | "error";

export interface Citation {
  policyId: string;
  title: string | null;
}

export interface Message {
  messageId: MessageId;
  role: Role;
  content: string;
  createdAt: string; // ISO-8601
  status: MessageStatus;
  /** AI only: KB policies the answer relied on. Mirrors ChatResponse.citations. */
  citations?: Citation[];
  /** AI only: failure text shown with a retry action. */
  error?: string;
}

export interface Turn {
  turnId: TurnId;
  human: Message;
  ai: Message;
}

export interface Conversation {
  conversationId: ConversationId;
  title: string;
  createdAt: string;
  updatedAt: string;
  turns: Turn[];
  /** Only the sidebar summary is known; the turns are fetched when the conversation is opened. */
  needsTurns?: boolean;
  /** Fetching the turns failed; shown with a retry action. */
  loadError?: string;
}

/** The signed-in customer (GET /auth/me), or MOCK_CUSTOMER in mock mode. */
export interface Customer {
  customerId: string;
  name: string;
  email: string;
}
