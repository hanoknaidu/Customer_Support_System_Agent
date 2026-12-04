import { afterEach, describe, expect, it, vi } from "vitest";
import { loadSession, saveSession, signIn } from "../api/authClient";

function memoryStorage() {
  const map = new Map<string, string>();
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => void map.set(k, v),
    removeItem: (k: string) => void map.delete(k),
  };
}

afterEach(() => vi.unstubAllGlobals());

describe("auth session storage", () => {
  const customer = { customerId: "CUST1001", name: "A B", email: "a@b.c" };

  it("round-trips a live session and drops an expiring one", () => {
    const store = memoryStorage();
    saveSession({ token: "t", expiresAt: Date.now() + 3_600_000, customer }, store);
    expect(loadSession(store)?.token).toBe("t");
    saveSession({ token: "t", expiresAt: Date.now() + 1_000, customer }, store);
    expect(loadSession(store)).toBeNull();
  });

  it("ignores corrupt data", () => {
    const store = memoryStorage();
    store.setItem("support-chat:auth:v1", "{nope");
    expect(loadSession(store)).toBeNull();
  });
});

describe("signIn", () => {
  it("verifies the order, then fetches the customer's profile with the new token", async () => {
    const store = memoryStorage();
    vi.stubGlobal("sessionStorage", store);
    const fetch = vi.fn(async (url: string) =>
      url.endsWith("/auth/token")
        ? new Response(JSON.stringify({ access_token: "tok", expires_in: 3600 }), { status: 200 })
        : new Response(JSON.stringify({ customer_id: "CUST1001", first_name: "Ana", last_name: "Lee", email: "a@b.c" }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetch);
    const s = await signIn(" ORD-100001 ", "a@b.c");
    expect(s.customer).toEqual({ customerId: "CUST1001", name: "Ana Lee", email: "a@b.c" });
    const tokenBody = JSON.parse((fetch.mock.calls[0] as unknown as [string, RequestInit])[1].body as string);
    expect(tokenBody).toEqual({ grant_type: "order_verification", order_number: "ORD-100001", email: "a@b.c" });
    expect((fetch.mock.calls[1] as unknown as [string, RequestInit])[1].headers).toMatchObject({ Authorization: "Bearer tok" });
    expect(loadSession(store)?.token).toBe("tok");
  });
});

describe("signIn errors", () => {
  it("shows the server's reason for a failed verification, not a session-expired message", async () => {
    vi.stubGlobal("sessionStorage", memoryStorage());
    vi.stubGlobal("fetch", vi.fn(async () =>
      new Response(JSON.stringify({ error: { code: "VERIFICATION_FAILED", message: "We couldn't verify those details." } }), { status: 401 }),
    ));
    await expect(signIn("ORD-100001", "x@y.z")).rejects.toMatchObject({
      code: "VERIFICATION_FAILED",
      message: "We couldn't verify those details.",
    });
  });
});
