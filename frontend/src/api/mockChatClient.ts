import type { Conversation, ConversationId, Turn } from "../types";
import {
  RequestAbortedError,
  type ChatClient,
  type ConversationSummary,
  type ModelOption,
  type SendMessageRequest,
  type SendMessageResponse,
} from "./chatClient";
import { mockAgentReply } from "./mockAgent";
import { seedState } from "./seed";

export interface MockChatClientOptions {
  /** Simulated agent latency range in ms. */
  minDelayMs?: number;
  maxDelayMs?: number;
  /** Starting conversations; defaults to the seeded demo history. */
  conversations?: Conversation[];
}

/** Mirrors a backend with only an Anthropic key: the OpenAI models are listed but not selectable. */
export const MOCK_MODELS: ModelOption[] = [
  { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", provider: "anthropic", available: true, isDefault: true },
  { id: "claude-opus-5-5", label: "Claude Opus 5.5", provider: "anthropic", available: true, isDefault: false },
  { id: "claude-haiku-5-5", label: "Claude Haiku 5.5", provider: "anthropic", available: true, isDefault: false },
  { id: "gpt-6.2-sol", label: "GPT-6.2 Sol", provider: "openai", available: false, isDefault: false },
  { id: "gpt-6-luna", label: "GPT-6 Luna", provider: "openai", available: false, isDefault: false },
];

/** Type this phrase into a message to exercise the error-and-retry path. */
export const SIMULATE_ERROR_PHRASE = "#fail";

/**
 * Backend-free client (VITE_USE_MOCK=true): answers from the in-browser mock agent after a realistic
 * delay and keeps conversations in memory. It honours AbortSignal the way fetch does, so Stop behaves
 * the same as with the HTTP client.
 */
export class MockChatClient implements ChatClient {
  private readonly minDelayMs: number;
  private readonly maxDelayMs: number;
  private readonly store = new Map<ConversationId, Conversation>();

  constructor(options: MockChatClientOptions = {}) {
    this.minDelayMs = options.minDelayMs ?? 900;
    this.maxDelayMs = options.maxDelayMs ?? 1800;
    for (const c of options.conversations ?? seedState().conversations) this.store.set(c.conversationId, c);
  }

  async listConversations(): Promise<ConversationSummary[]> {
    return [...this.store.values()].map(({ conversationId, title, createdAt, updatedAt }) => ({
      conversationId,
      title,
      createdAt,
      updatedAt,
    }));
  }

  async loadTurns(conversationId: ConversationId): Promise<Turn[]> {
    return this.store.get(conversationId)?.turns ?? [];
  }

  async createConversation(conversationId: ConversationId): Promise<void> {
    if (this.store.has(conversationId)) return;
    const at = new Date().toISOString();
    this.store.set(conversationId, { conversationId, title: "", createdAt: at, updatedAt: at, turns: [] });
  }

  async deleteConversation(conversationId: ConversationId): Promise<void> {
    this.store.delete(conversationId);
  }

  async listModels(): Promise<ModelOption[]> {
    return MOCK_MODELS;
  }

  sendMessage(request: SendMessageRequest): Promise<SendMessageResponse> {
    const { message, context, customer, signal } = request;
    const delay = this.minDelayMs + Math.random() * (this.maxDelayMs - this.minDelayMs);

    return new Promise((resolve, reject) => {
      if (signal?.aborted) return reject(new RequestAbortedError());

      const timer = setTimeout(() => {
        signal?.removeEventListener("abort", onAbort);
        if (message.includes(SIMULATE_ERROR_PHRASE)) {
          reject(new Error("The support assistant is unavailable right now."));
          return;
        }
        const { reply, citations } = mockAgentReply(message, context.history, customer);
        resolve({ reply, citations });
      }, delay);

      function onAbort() {
        clearTimeout(timer);
        reject(new RequestAbortedError());
      }
      signal?.addEventListener("abort", onAbort, { once: true });
    });
  }
}
