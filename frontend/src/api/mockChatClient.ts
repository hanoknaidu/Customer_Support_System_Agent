import { mockAgentReply } from "./mockAgent";
import {
  RequestAbortedError,
  type ChatClient,
  type SendMessageRequest,
  type SendMessageResponse,
} from "./chatClient";

export interface MockChatClientOptions {
  /** Simulated agent latency range in ms. */
  minDelayMs?: number;
  maxDelayMs?: number;
}

/** Type this phrase into a message to exercise the error-and-retry path. */
export const SIMULATE_ERROR_PHRASE = "#fail";

/**
 * Phase 1 client: answers from the in-browser mock agent after a realistic delay. It honours
 * AbortSignal the way fetch does, so Stop behaves the same once the HTTP client replaces this.
 */
export class MockChatClient implements ChatClient {
  private readonly minDelayMs: number;
  private readonly maxDelayMs: number;

  constructor(options: MockChatClientOptions = {}) {
    this.minDelayMs = options.minDelayMs ?? 900;
    this.maxDelayMs = options.maxDelayMs ?? 1800;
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
