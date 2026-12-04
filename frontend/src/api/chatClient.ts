import type { AgentContext } from "../lib/context";
import type { Citation, ConversationId, Customer, MessageId, Turn } from "../types";

/**
 * The one seam between the UI and the backend. HttpChatClient talks to the FastAPI Agentic APIs;
 * MockChatClient answers in the browser (VITE_USE_MOCK=true) for demos without a backend.
 *
 * Wire mapping (backend/app/schemas/agent.py):
 *   conversationId       ↔ session_id
 *   listConversations    ← GET    /agent/sessions                     (ConversationOut page)
 *   loadTurns            ← GET    /agent/sessions/{id}/messages        (MessageOut pages → turns)
 *   createConversation   → POST   /agent/sessions                     (idempotent)
 *   deleteConversation   → DELETE /agent/sessions/{id}
 *   listModels           ← GET    /agent/models                       (ModelOut[]: the model picker)
 *   sendMessage          → POST   /agent/chat/stream                  (SSE: accepted, message, done | error)
 *     model              → model (omitted when unset: the server uses its default)
 *     customer           → customer_id ("me": the token decides who the customer is)
 *     message            → message
 *     context.history    → not sent: the backend rebuilds history from session_id
 *     reply / citations  ← message.reply / message.citations[] {policy_id, title}
 *     messageId          ← message.message_id (the stored assistant message)
 */
export interface SendMessageRequest {
  customer: Customer;
  conversationId: ConversationId;
  humanMessageId: MessageId;
  message: string;
  context: AgentContext;
  /** Catalog model id from listModels(). Omit to let the server use its default. */
  model?: string;
  signal?: AbortSignal;
}

/** One entry in the model picker. Unavailable models (no API key on the server) are shown disabled. */
export interface ModelOption {
  id: string;
  label: string;
  provider: string;
  available: boolean;
  isDefault: boolean;
}

export interface SendMessageResponse {
  reply: string;
  citations: Citation[];
  messageId?: MessageId;
}

/** A sidebar entry, before its turns are loaded. */
export interface ConversationSummary {
  conversationId: ConversationId;
  title: string;
  createdAt: string;
  updatedAt: string;
}

export interface ChatClient {
  listConversations(): Promise<ConversationSummary[]>;
  loadTurns(conversationId: ConversationId): Promise<Turn[]>;
  createConversation(conversationId: ConversationId): Promise<void>;
  deleteConversation(conversationId: ConversationId): Promise<void>;
  listModels(): Promise<ModelOption[]>;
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
