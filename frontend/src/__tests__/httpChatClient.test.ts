import { afterEach, describe, expect, it, vi } from "vitest";
import { RequestAbortedError, type SendMessageRequest } from "../api/chatClient";
import { ApiError, UnauthorizedError } from "../api/http";
import { HttpChatClient } from "../api/httpChatClient";

const sse = (...events: [string, unknown][]) =>
  new Response(events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join(": keep-alive\n\n"), {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });

const req = (signal?: AbortSignal): SendMessageRequest => ({
  customer: { customerId: "CUST1001", name: "A B", email: "a@b.c" },
  conversationId: "conv-1",
  humanMessageId: "h1",
  message: "Where is my order?",
  context: { conversationId: "conv-1", history: [] },
  signal,
});

const message = { reply: "Delivered.", citations: [{ policy_id: "SHIP-004", title: "Tracking" }], message_id: "a1" };

function mockFetch(...responses: (Response | Error)[]) {
  const fn = vi.fn(async () => {
    const next = responses.shift();
    if (!next) throw new Error("unexpected fetch");
    if (next instanceof Error) throw next;
    return next;
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("HttpChatClient.sendMessage", () => {
  it("posts to the stream endpoint with the token and returns the message event", async () => {
    const fetch = mockFetch(sse(["accepted", {}], ["message", message], ["done", {}]));
    const res = await new HttpChatClient("tok").sendMessage(req());
    expect(res).toEqual({ reply: "Delivered.", citations: [{ policyId: "SHIP-004", title: "Tracking" }], messageId: "a1" });
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/agent/chat/stream");
    expect(init.headers).toMatchObject({ Authorization: "Bearer tok", Accept: "text/event-stream" });
    expect(JSON.parse(init.body as string)).toEqual({ customer_id: "me", session_id: "conv-1", message: "Where is my order?" });
  });

  it("sends the chosen model when one is set", async () => {
    const fetch = mockFetch(sse(["accepted", {}], ["message", message], ["done", {}]));
    await new HttpChatClient("tok").sendMessage({ ...req(), model: "claude-haiku-5-5" });
    const [, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(init.body as string)).toMatchObject({ model: "claude-haiku-5-5" });
  });

  it("turns an error event into an ApiError with the server's code", async () => {
    mockFetch(sse(["accepted", {}], ["error", { status: 503, code: "AGENT_TIMEOUT", message: "Too slow." }]));
    await expect(new HttpChatClient("tok").sendMessage(req())).rejects.toMatchObject({ code: "AGENT_TIMEOUT", status: 503 });
  });

  it("fails clearly when the stream ends without a reply", async () => {
    mockFetch(sse(["accepted", {}]));
    await expect(new HttpChatClient("tok").sendMessage(req())).rejects.toThrow(/closed before the reply/);
  });

  it("retries briefly while the conversation is still busy (Stop then Regenerate)", async () => {
    vi.useFakeTimers();
    const busy = () => json(409, { error: { code: "SESSION_BUSY", message: "busy" } });
    mockFetch(busy(), busy(), sse(["message", message]));
    const pending = new HttpChatClient("tok").sendMessage(req());
    await vi.runAllTimersAsync();
    await expect(pending).resolves.toMatchObject({ reply: "Delivered." });
  });

  it("maps an abort to RequestAbortedError", async () => {
    const controller = new AbortController();
    controller.abort();
    mockFetch(new DOMException("aborted", "AbortError"));
    await expect(new HttpChatClient("tok").sendMessage(req(controller.signal))).rejects.toBeInstanceOf(RequestAbortedError);
  });

  it("signals sign-out on 401", async () => {
    mockFetch(json(401, { error: { code: "UNAUTHENTICATED", message: "no" } }));
    const onUnauthorized = vi.fn();
    await expect(new HttpChatClient("tok", onUnauthorized).sendMessage(req())).rejects.toBeInstanceOf(UnauthorizedError);
    expect(onUnauthorized).toHaveBeenCalledOnce();
  });
});

describe("HttpChatClient conversations", () => {
  it("lists every page of conversations as sidebar summaries", async () => {
    const item = (id: string) => ({ session_id: id, title: id, created_at: "c", last_activity_at: "u", status: "active" });
    mockFetch(
      json(200, { items: [item("a")], page: 1, page_size: 200, total: 2, has_next: true }),
      json(200, { items: [item("b")], page: 2, page_size: 200, total: 2, has_next: false }),
    );
    const list = await new HttpChatClient("tok").listConversations();
    expect(list).toEqual([
      { conversationId: "a", title: "a", createdAt: "c", updatedAt: "u" },
      { conversationId: "b", title: "b", createdAt: "c", updatedAt: "u" },
    ]);
  });

  it("loads turns, creates idempotently and deletes", async () => {
    const fetch = mockFetch(
      json(200, {
        items: [
          { message_id: "u1", run_id: "r", role: "user", content: "Q", created_at: "t" },
          { message_id: "a1", run_id: "r", role: "assistant", content: "A", created_at: "t", citations: [] },
        ],
        page: 1, page_size: 200, total: 2, has_next: false,
      }),
      json(201, {}),
      new Response(null, { status: 204 }),
    );
    const client = new HttpChatClient("tok");
    expect((await client.loadTurns("conv-1"))[0].ai.content).toBe("A");
    await client.createConversation("conv-1");
    await client.deleteConversation("conv-1");
    const calls = fetch.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([u, i]) => `${i.method} ${u}`)).toEqual([
      "GET /api/v1/agent/sessions/conv-1/messages?page=1&page_size=200",
      "POST /api/v1/agent/sessions",
      "DELETE /api/v1/agent/sessions/conv-1",
    ]);
  });

  it("surfaces backend errors with code and Retry-After", async () => {
    mockFetch(json(429, { error: { code: "RATE_LIMITED", message: "slow" } }, { "Retry-After": "7" }));
    const err = await new HttpChatClient("tok").listConversations().catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ code: "RATE_LIMITED", retryAfterS: 7 });
  });
});

describe("HttpChatClient.listModels", () => {
  it("maps the picker options, keeping keyless models as unavailable", async () => {
    const fetch = mockFetch(
      json(200, [
        { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", provider: "anthropic", context_window: 1, available: true, default: true },
        { id: "gpt-6-luna", label: "GPT-6 Luna", provider: "openai", context_window: 1, available: false, default: false },
      ]),
    );
    expect(await new HttpChatClient("tok").listModels()).toEqual([
      { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", provider: "anthropic", available: true, isDefault: true },
      { id: "gpt-6-luna", label: "GPT-6 Luna", provider: "openai", available: false, isDefault: false },
    ]);
    expect((fetch.mock.calls[0] as unknown as [string])[0]).toBe("/api/v1/agent/models");
  });
});
