/**
 * Thin fetch wrapper for the FastAPI backend. Every error the backend returns uses one envelope:
 *   { "error": { "code", "message", "request_id", "details" } }
 * which becomes an ApiError here, so callers branch on `code`, never on message text.
 */

/** Same-origin in development (Vite proxies /api to the backend); set VITE_API_BASE_URL otherwise. */
export const API_BASE = `${(import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "")}/api/v1`;

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly requestId?: string,
    readonly retryAfterS?: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/**
 * A 401. On an authenticated call it means the session ended (token expired or revoked) and the app
 * returns to sign-in; on sign-in itself it carries the server's reason ("We couldn't verify those details").
 */
export class UnauthorizedError extends ApiError {
  constructor(code = "UNAUTHENTICATED", message = "Your session has ended. Please sign in again.", requestId?: string) {
    super(401, code, message, requestId);
    this.name = "UnauthorizedError";
  }
}

interface ErrorEnvelope {
  error?: { code?: string; message?: string; request_id?: string };
}

export async function toApiError(res: Response): Promise<ApiError> {
  let body: ErrorEnvelope = {};
  try {
    body = (await res.json()) as ErrorEnvelope;
  } catch {
    // Not JSON (a proxy error page, for example): fall through to the generic message.
  }
  if (res.status === 401) return new UnauthorizedError(body.error?.code, body.error?.message, body.error?.request_id);
  const retry = Number(res.headers.get("Retry-After"));
  return new ApiError(
    res.status,
    body.error?.code ?? `HTTP_${res.status}`,
    body.error?.message ?? "Something went wrong.",
    body.error?.request_id,
    Number.isFinite(retry) && retry > 0 ? retry : undefined,
  );
}

/** Network failures (server down, offline) surface as one readable error. */
export class NetworkError extends Error {
  constructor() {
    super("We couldn't reach customer support. Check your connection and try again.");
    this.name = "NetworkError";
  }
}

export interface RequestOptions {
  method?: "GET" | "POST" | "DELETE";
  token?: string;
  body?: unknown;
  signal?: AbortSignal;
  accept?: string;
}

/** Sends a request and returns the raw Response once it is known to be a 2xx. */
export async function request(path: string, options: RequestOptions = {}): Promise<Response> {
  const headers: Record<string, string> = { Accept: options.accept ?? "application/json" };
  if (options.token) headers.Authorization = `Bearer ${options.token}`;
  if (options.body !== undefined) headers["Content-Type"] = "application/json";

  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method: options.method ?? "GET",
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new NetworkError();
  }
  if (!res.ok) throw await toApiError(res);
  return res;
}

export async function requestJson<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const res = await request(path, options);
  return (await res.json()) as T;
}

/**
 * Wording for the errors a customer can actually hit while chatting. Anything else shows the
 * backend's own message, which is already written for customers.
 */
export function customerMessage(err: unknown): string {
  if (err instanceof ApiError) {
    switch (err.code) {
      case "SESSION_BUSY":
        return "The assistant is still answering your previous message.";
      case "AGENT_UNAVAILABLE":
        return "The assistant isn't available right now. Please try again in a few minutes.";
      case "AGENT_TIMEOUT":
        return "The assistant took too long to respond.";
      case "RATE_LIMITED":
        return `You're sending messages quickly. Please wait ${err.retryAfterS ?? "a few"} seconds.`;
      case "MODEL_NOT_AVAILABLE":
        return "That model isn't available right now. Choose another model and try again.";
      case "SESSION_NOT_FOUND":
        return "This conversation is no longer available.";
      case "INTERNAL_ERROR":
        return "Something went wrong on our side.";
      default:
        return err.message;
    }
  }
  if (err instanceof Error) return err.message;
  return "Something went wrong.";
}
