import type { Customer } from "../types";
import { requestJson } from "./http";

/**
 * Customer sign-in: order number + the email used at checkout (POST /auth/token, policy ACCT-001).
 * The token lives in sessionStorage, so it is gone when the tab closes and never shared across tabs
 * or written to disk beyond the browser session.
 */

export interface AuthSession {
  token: string;
  expiresAt: number; // epoch ms
  customer: Customer;
}

const KEY = "support-chat:auth:v1";
/** Sign out a little before the server would reject the token, so a send never fails half-way. */
const EXPIRY_MARGIN_MS = 30_000;

interface TokenResponse {
  access_token: string;
  expires_in: number;
}

interface MeOut {
  customer_id: string;
  first_name: string;
  last_name: string;
  email: string;
}

export async function signIn(orderNumber: string, email: string): Promise<AuthSession> {
  const token = await requestJson<TokenResponse>("/auth/token", {
    method: "POST",
    body: { grant_type: "order_verification", order_number: orderNumber.trim(), email: email.trim() },
  });
  const me = await requestJson<MeOut>("/auth/me", { token: token.access_token });
  const session: AuthSession = {
    token: token.access_token,
    expiresAt: Date.now() + token.expires_in * 1000,
    customer: { customerId: me.customer_id, name: `${me.first_name} ${me.last_name}`.trim(), email: me.email },
  };
  saveSession(session);
  return session;
}

export function loadSession(storage: Pick<Storage, "getItem"> = sessionStorage): AuthSession | null {
  try {
    const raw = storage.getItem(KEY);
    if (!raw) return null;
    const s = JSON.parse(raw) as Partial<AuthSession>;
    if (typeof s.token !== "string" || typeof s.expiresAt !== "number" || !s.customer) return null;
    if (s.expiresAt - EXPIRY_MARGIN_MS <= Date.now()) return null;
    return s as AuthSession;
  } catch {
    return null;
  }
}

export function saveSession(session: AuthSession, storage: Pick<Storage, "setItem"> = sessionStorage): void {
  try {
    storage.setItem(KEY, JSON.stringify(session));
  } catch {
    // Storage disabled: the session still works until the page reloads.
  }
}

export function clearSession(storage: Pick<Storage, "removeItem"> = sessionStorage): void {
  try {
    storage.removeItem(KEY);
  } catch {
    // Nothing to clear.
  }
}

/** Milliseconds until the session should end, for a sign-out timer. */
export function msUntilExpiry(session: AuthSession): number {
  return Math.max(0, session.expiresAt - EXPIRY_MARGIN_MS - Date.now());
}
