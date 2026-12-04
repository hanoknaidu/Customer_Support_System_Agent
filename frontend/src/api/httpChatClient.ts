import { messagesToTurns, type MessageOut } from "../lib/turns";
import type { ConversationId, Turn } from "../types";
import {
  RequestAbortedError,
  type ChatClient,
  type ConversationSummary,
  type ModelOption,
  type SendMessageRequest,
  type SendMessageResponse,
} from "./chatClient";
import { ApiError, UnauthorizedError, request, requestJson } from "./http";
import { readSse } from "./sse";

interface Page<T> {
  items: T[];
  page: number;
  page_size: number;
  total: number;
  has_next: boolean;
}

interface ConversationOut {
  session_id: string;
  title: string;
  created_at: string;
  last_activity_at: string;
}

interface ModelOut {
  id: string;
  label: string;
  provider: string;
  context_window: number;
  available: boolean;
  default: boolean;
}

interface StreamMessage {
  reply: string;
  citations: { policy_id: string; title: string | null }[];
  message_id: string | null;
}

interface StreamError {
  status: number;
  code: string;
  message: string;
  request_id?: string;
}

const PAGE_SIZE = 200;
/** Stop cancels the run on the server; this covers the moment before it lets go of the conversation. */
const BUSY_RETRY_DELAYS_MS = [400, 800, 1600];

const isAbort = (err: unknown) => err instanceof DOMException && err.name === "AbortError";

function wait(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(new RequestAbortedError());
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(new RequestAbortedError());
      },
      { once: true },
    );
  });
}

export class HttpChatClient implements ChatClient {
  /** `onUnauthorized` runs when the token is rejected, so the app can return to sign-in. */
  constructor(
    private readonly token: string,
    private readonly onUnauthorized: () => void = () => {},
  ) {}

  private async guard<T>(fn: () => Promise<T>): Promise<T> {
    try {
      return await fn();
    } catch (err) {
      if (err instanceof UnauthorizedError) this.onUnauthorized();
      throw err;
    }
  }

  listConversations(): Promise<ConversationSummary[]> {
    return this.guard(async () => {
      const out: ConversationSummary[] = [];
      for (let page = 1; ; page++) {
        const res = await requestJson<Page<ConversationOut>>(`/agent/sessions?page=${page}&page_size=${PAGE_SIZE}`, {
          token: this.token,
        });
        out.push(
          ...res.items.map((c) => ({
            conversationId: c.session_id,
            title: c.title,
            createdAt: c.created_at,
            updatedAt: c.last_activity_at,
          })),
        );
        if (!res.has_next) return out;
      }
    });
  }

  loadTurns(conversationId: ConversationId): Promise<Turn[]> {
    return this.guard(async () => {
      const messages: MessageOut[] = [];
      for (let page = 1; ; page++) {
        const res = await requestJson<Page<MessageOut>>(
          `/agent/sessions/${encodeURIComponent(conversationId)}/messages?page=${page}&page_size=${PAGE_SIZE}`,
          { token: this.token },
        );
        messages.push(...res.items);
        if (!res.has_next) return messagesToTurns(messages);
      }
    });
  }

  createConversation(conversationId: ConversationId): Promise<void> {
    return this.guard(async () => {
      await request("/agent/sessions", { method: "POST", token: this.token, body: { session_id: conversationId } });
    });
  }

  deleteConversation(conversationId: ConversationId): Promise<void> {
    return this.guard(async () => {
      await request(`/agent/sessions/${encodeURIComponent(conversationId)}`, { method: "DELETE", token: this.token });
    });
  }

  listModels(): Promise<ModelOption[]> {
    return this.guard(async () => {
      const models = await requestJson<ModelOut[]>("/agent/models", { token: this.token });
      return models.map((m) => ({
        id: m.id,
        label: m.label,
        provider: m.provider,
        available: m.available,
        isDefault: m.default,
      }));
    });
  }

  sendMessage(req: SendMessageRequest): Promise<SendMessageResponse> {
    return this.guard(async () => {
      for (let attempt = 0; ; attempt++) {
        try {
          return await this.streamTurn(req);
        } catch (err) {
          const busy = err instanceof ApiError && err.code === "SESSION_BUSY";
          if (!busy || attempt >= BUSY_RETRY_DELAYS_MS.length) throw err;
          await wait(BUSY_RETRY_DELAYS_MS[attempt], req.signal);
        }
      }
    });
  }

  private async streamTurn({ conversationId, message, model, signal }: SendMessageRequest): Promise<SendMessageResponse> {
    try {
      const res = await request("/agent/chat/stream", {
        method: "POST",
        token: this.token,
        accept: "text/event-stream",
        body: { customer_id: "me", session_id: conversationId, message, ...(model ? { model } : {}) },
        signal,
      });
      if (!res.body) throw new Error("The reply could not be read.");

      let result: SendMessageResponse | null = null;
      for await (const { event, data } of readSse(res.body)) {
        if (event === "message") {
          const m = JSON.parse(data) as StreamMessage;
          result = {
            reply: m.reply,
            citations: m.citations.map((c) => ({ policyId: c.policy_id, title: c.title })),
            messageId: m.message_id ?? undefined,
          };
        } else if (event === "error") {
          const e = JSON.parse(data) as StreamError;
          throw new ApiError(e.status, e.code, e.message, e.request_id);
        } else if (event === "done") {
          break;
        }
        // "accepted" needs no handling; unknown events (the agent phase's "delta") are ignored.
      }
      if (result) return result;
      throw new Error("The connection closed before the reply arrived.");
    } catch (err) {
      if (isAbort(err) || signal?.aborted) throw new RequestAbortedError();
      throw err;
    }
  }
}
