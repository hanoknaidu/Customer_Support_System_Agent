# Agentic Customer Support System — Architecture & API Design

> Written for engineers building on, reviewing, or operating the system. Pair it with the root
> [README](../README.md) (setup, running, testing) and the live OpenAPI docs at `/docs`.

## 1. What the system does

A customer asks a question in chat. A LangGraph agent decides whether the answer needs the
**Knowledge Base** (`_KB/`, 80 policy articles), **transactional data** (the `_DB/` commerce
database, now in PostgreSQL), or both. It gets that information only through **Tool APIs**, then
answers with the governing policy IDs cited. Money-moving actions (refunds, returns, cancellations,
goodwill credits) are *proposed*, not performed. They run only after the customer explicitly
confirms, and anything above the $100 agent limit goes to a human approval queue.

```
 Frontend / chat widget
        │  customer JWT (scopes: agent:chat, agent:read only)
        ▼
 ┌─────────────────────────── Agentic APIs  /api/v1/agent/* ───────────────────────────┐
 │  chat · confirm/decline action · sessions · messages · traces · runs · steps · health │
 └───────────────┬──────────────────────────────────────────────────────────────────────┘
                 │ AgentService (run lifecycle, single-flight per session)
                 ▼
 ┌──────────── LangGraph run ─────────────┐        ┌── agent persistence (own tables) ──┐
 │ guard → classify → agent ⇄ tools → finalize │──▶ │ sessions, messages, runs, steps,    │
 └──────────┬─────────────────────────────┘        │ tool invocations, pending actions   │
            │ ToolApiClient: HTTP + delegated JWT  └─────────────────────────────────────┘
            │ (cid = customer, act = agent run, read scopes; one write scope only on confirm)
            ▼
 ┌─────────────────────────── Tool APIs  /api/v1/{customers,orders,products,kb,support-tickets} ─┐
 │ routers (HTTP only) → services (business rules + policy engine) → repositories (SQL only)     │
 └───────────────┬──────────────────────────────────────────────────────────────────────────────┘
                 ▼
        PostgreSQL (34 commerce tables ported from _DB + audit + idempotency)
```

The agent has **no database session for commerce data** and no way to issue SQL. Its only route
to orders, refunds and the KB is the same HTTP contract any other client uses, carrying the same
authentication, validation, rate limits and audit logging.

## 2. Two categories of API

### 2.1 Tool APIs (backend business APIs)

Consumed by the agent with a delegated token, or by staff. **Customer tokens are rejected (403)**,
so the frontend cannot bypass the agent. `{customer_id}` is a public reference (`CUST1001`) or `me`;
`{order_id}` is the order number (`ORD-100001`). Surrogate integer keys are never exposed.

**A. Customers** — scope `customers:read` (orders list: `orders:read`, tickets: `tickets:read`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/customers/{customer_id}` | Profile: name, loyalty tier, account status, **masked** email |
| GET | `/customers/{customer_id}/account` | Store-credit balance, masked payment methods, order and open-ticket counts |
| GET | `/customers/{customer_id}/addresses` | Saved addresses (audited read) |
| GET | `/customers/{customer_id}/orders` | Orders; filter `status`, `placed_from`, `placed_to`; sort `placed_at`, `order_value`, `status` (`-` for desc); paginated |
| GET | `/customers/{customer_id}/tickets` | Support tickets; filter `status`; sort; paginated |

**B. Orders** — scope `orders:read`

| Method | Path | Purpose |
|---|---|---|
| GET | `/orders/{order_id}` | Items, amounts, **order value** (GLOSS-001), shipments, refund count, open dispute |
| GET | `/orders/{order_id}/status` | Status + meaning + next step (ORD-005) |
| GET | `/orders/{order_id}/tracking` | Carrier, tracking link, scan history, split-shipment detection, days late, guidance with policy IDs |
| GET | `/orders/{order_id}/delivery-estimate` | Promised vs carrier ETA, days late (DELAY-002), delay-credit eligibility (DELAY-001) |
| GET | `/orders/{order_id}/items` | Lines with `order_item_id`, SKU, price, return policy class |
| GET | `/orders/{order_id}/payment` | Authorizations/captures/refunds/declines, masked method, dispute flag (audited) |
| GET | `/orders/{order_id}/history` | Status timeline (`recorded` or `derived` from fulfillment facts) |
| GET | `/orders/{order_id}/invoice` | Invoice / receipt (PAY-006) (audited) |

**C. Refunds & returns** — eligibility reads use `orders:read`; writes need a write scope + `Idempotency-Key`

| Method | Path | Scope | Purpose |
|---|---|---|---|
| GET | `/orders/{order_id}/refund-eligibility?reason=` | orders:read | Verdict, reasons, policy IDs, estimated refund breakdown, return/evidence/approval requirements. **Never refunds.** |
| GET | `/orders/{order_id}/return-eligibility?reason=` | orders:read | Per-line returnability, conditions, restocking fee, who pays return shipping |
| GET | `/orders/{order_id}/cancellation-eligibility` | orders:read | Cancellable? Void authorization vs refund capture; approval needed? |
| GET | `/orders/{order_id}/refunds` | orders:read | Refund records + expected posting time (REF-004) |
| GET | `/orders/{order_id}/returns` | orders:read | RMAs and status |
| POST | `/orders/{order_id}/returns` | returns:write | Create an RMA (fees, label payer, instructions) |
| POST | `/orders/{order_id}/refunds` | refunds:write | 201 refund issued (≤ $100) or **202** queued for human approval (> $100) |
| POST | `/orders/{order_id}/cancellation` | orders:cancel | Cancel unshipped order; void auth or refund to original method (DELAY-003) |
| POST | `/orders/{order_id}/delay-credits` | credits:write | DELAY-001 goodwill store credit, max one per order |

**D. Additional business APIs**

| Method | Path | Scope | Purpose |
|---|---|---|---|
| GET | `/products?q=&category=&in_stock=&sort=` | products:read | Catalog search, paginated |
| GET | `/products/categories` · `/products/{sku}` | products:read | Categories; product detail with return rules and warranty |
| GET | `/kb/search?q=&category=&limit=` | kb:read | Ranked policy chunks with `policy_id`, section, score, `agent_reference_only` |
| GET | `/kb/articles` · `/kb/articles/{policy_id}` | kb:read | Article index; full article |
| POST | `/support-tickets` | tickets:write | Ticket, optional damaged/wrong/missing **claim**, or escalation (`escalate: true`). Repeat contact on the same order and category updates the open ticket and escalates on the third contact (ESC-005) |
| GET | `/support-tickets/{ticket_number}` | tickets:read | Ticket with messages |
| GET | `/approvals?status=` | approvals:read (staff) | Human approval queue |
| POST | `/approvals/{approval_id}/decision` | approvals:decide (staff) | Approve/reject. Enforces the staff member's `approval_limit_cents`; approving an executable refund issues it |
| POST | `/auth/token` | public, IP rate-limited | `order_verification` (order number + checkout email, ACCT-001) → customer token. `dev_staff` only when `AUTH_DEV_STAFF_LOGIN=true` |

GET endpoints are strictly read-only (a test asserts no refund rows appear after calling every
eligibility endpoint).

### 2.2 Agentic APIs (orchestration layer)

All take a **customer** token (`agent:chat` / `agent:read`). Staff with `agent:admin` can read any
session.

| Method | Path | Purpose |
|---|---|---|
| POST | `/agent/chat` | Run one agent turn. Body `{customer_id, session_id?, message}`; `customer_id` must match the token |
| POST | `/agent/sessions/{session_id}/actions/{action_id}/confirm` | Execute a proposed action (button path) |
| POST | `/agent/sessions/{session_id}/actions/{action_id}/decline` | Discard a proposed action |
| GET | `/agent/sessions/{session_id}` | Session info, message/run counts, active run, pending actions |
| GET | `/agent/sessions/{session_id}/messages` | Conversation history (sanitized), paginated |
| GET | `/agent/sessions/{session_id}/actions` | Proposed actions and outcomes |
| GET | `/agent/sessions/{session_id}/traces` | Every run in the session with steps and tool invocations |
| GET | `/agent/runs/{run_id}` | Status, intent, model, token usage (incl. cache reads), policy IDs, duration, error |
| GET | `/agent/runs/{run_id}/steps` | Ordered execution events |
| GET | `/agent/runs/{run_id}/tools` | Tool invocations: templated route, HTTP status, outcome, attempts, latency, redacted summary |
| GET | `/agent/runs/{run_id}/trace` | Run + user message + final response + steps + tools |
| GET | `/agent/tools` | The tool catalog the model sees (name, description, kind, HTTP mapping, JSON schema) |
| GET | `/agent/health` | Postgres, KB, LLM (configured? circuit state), Tool API circuit, Redis |

Platform endpoints: `/healthz` (liveness), `/readyz` (Postgres + KB), `/metrics` (Prometheus).

## 3. How the two categories communicate

1. The frontend calls `POST /agent/chat` with the customer's JWT.
2. `AgentService` checks that `customer_id` matches the token, gets or creates the session, and
   atomically claims the session's single run slot (a conditional `UPDATE`, safe across replicas;
   a concurrent second message gets `409 SESSION_BUSY`).
3. It mints a **delegated agent token**: `sub=agent:{cid}`, `cid`, `act={sub: support-agent, run_id}`,
   Tool API *read* scopes plus `tickets:write`, valid for 5 minutes.
4. The graph runs. Each tool call becomes an HTTP request to a Tool API through `ToolApiClient`:
   - `{me}` in paths is bound to the authenticated customer; the model never supplies a customer ID.
   - Timeouts are 10s (2s connect). GETs and idempotency-keyed POSTs are retried with jittered
     exponential backoff, behind a circuit breaker.
   - `X-Request-ID` (correlation) and `X-Agent-Run-Id` are forwarded, so Tool API logs join the run.
   - By default the transport is the **in-process ASGI app**: the same HTTP contract with no network
     hop. Setting `TOOL_API_BASE_URL` splits the tiers into separate deployments without code changes.
5. The Tool API authenticates the delegated token and enforces ownership exactly as for a
   customer. A non-owned order returns **404** rather than 403, so existence is never confirmed.
6. Every step and tool invocation is persisted as a structured, redacted event while the run is
   in flight. The response returns the reply, intent, tools used, citations, token usage and,
   where relevant, `requires_confirmation` or `escalation`.

## 4. The agent (LangGraph)

```
START → guard → classify → agent ⇄ tools → finalize → END
```

| Node | Responsibility |
|---|---|
| `guard` | Deterministic input guardrails. Scrubs card numbers (Luhn), CVVs, passwords and OTPs **before** anything is stored or sent to the model. Flags prompt injection. Detects mandatory escalations: legal threat, safety, fraud, privacy request, chargeback filed, human requested, repeated abuse. Persists the sanitized message. |
| `classify` | One structured-output call (JSON schema) for intent, confidence, order numbers, whether an explicit action is requested, and sentiment. Falls back to a keyword heuristic if the model is unavailable. The intent is a hint and a trace field; it never selects a hard-coded tool sequence. |
| `agent` | One model turn over the 28-tool catalog. Routes to `tools` on `tool_use`, otherwise to `finalize`. After `AGENT_MAX_TOOL_ROUNDS` the model is forced to answer (`tool_choice: none`). |
| `tools` | Runs every `tool_use` block of the turn concurrently and returns all results in **one** user message. Validates arguments with Pydantic; invalid input, unknown tools and HTTP errors become `is_error` tool results the model can recover from. |
| `finalize` | Enforces post-conditions: a required escalation the model skipped is created by the platform, and a tool failure that blocked an answer triggers a GUARD-001 handoff. Scrubs third-party emails and card data from the reply, then sets the run status. |

**Tool catalog** (`GET /agent/tools`):

| Kind | Tools |
|---|---|
| Read (22: 20 customer, order, product and ticket tools + 2 KB tools) | `search_knowledge_base`, `get_policy_article`, `get_customer_profile`, `get_account_summary`, `get_customer_addresses`, `list_customer_orders`, `get_order_details`, `get_order_status`, `get_order_tracking`, `get_order_items`, `get_order_payment`, `get_order_history`, `get_order_invoice`, `get_delivery_estimate`, `check_refund_eligibility`, `check_return_eligibility`, `check_cancellation_eligibility`, `get_order_refunds`, `get_order_returns`, `search_products`, `get_product`, `list_support_tickets` |
| Low-risk write | `create_support_ticket` (incl. claims), `escalate_to_human` |
| Proposal (needs confirmation) | `propose_refund`, `propose_return`, `propose_order_cancellation`, `propose_delay_credit` |

Each tool has a when-to-call description, a Pydantic input model compiled to a strict JSON schema
(all properties required, optional ones nullable, `additionalProperties: false`), an HTTP mapping,
a compaction function that keeps the context lean, and typed error results. A contract test checks
that every tool maps to a real route in the published OpenAPI document.

### 4.1 Confirmation protocol (the human-in-the-loop gate)

"Can I get a refund?" is a question; the agent calls `check_refund_eligibility` and explains. Only
an explicit request leads to a `propose_*` call:

1. The agent layer calls the read-only eligibility API.
   - Ineligible: the verdict goes back to the model to explain, and no action is created.
   - Change-of-mind refund: becomes a **return-for-refund** proposal, because the refund is issued
     on receipt (REF-001, eval case 1).
   - Store-fault refund without photo evidence: the model is told to open a claim instead.
2. A **pending action** is stored with a customer-facing summary (amounts as pre-formatted
   strings), a preview, policy IDs and a 15-minute expiry. Nothing has executed.
3. The customer confirms by `POST …/actions/{id}/confirm` or by replying with an unambiguous "yes"
   when exactly one action is pending. "No" declines. This match is a deterministic regex, not the LLM.
4. The confirm path mints a token with **exactly one** write scope for that action type and calls
   the write API with `Idempotency-Key: agent-action-{action_id}`. The Tool API re-validates
   everything server-side under a row lock.
5. The result is stored on the action and answered from a template with exact amounts.

The model therefore never holds a write-capable token, and a confirmation can't execute twice.

## 5. Policy engine and Knowledge Base

* `app/domain/policies.py` is pure functions over plain fact objects, with the clock injected. It
  covers REF-001/002/003/005, PAY-004/005, RET-002/003/005/008/009, DMG-001/003/005/006, SHIP-006,
  ORD-001/003, DELAY-001/002/003/005, PROD-001…008 and ACCT-004. Every decision returns
  `verdict`, `reasons`, `next_steps` and `policy_ids`.
* **Parity with the database:** `python -m scripts.verify_policy_parity` compares the engine with
  `_DB`'s `v_refund_eligibility` view for all 6,011 orders. 5,449 verdicts are identical and 0 are
  unexpected. The 562 differences are all KB rules the view doesn't encode: holiday extension 327,
  cancelled 153, lost in transit 37, non-returnable 24, approval already queued 21.
* **KB drift guard:** a test fails if any article's `approval_limit_usd` front matter disagrees with
  `AGENT_APPROVAL_LIMIT_CENTS`, or if REF-001 and DELAY-001 drift from the configured window and tiers.
* **Retrieval:** articles are chunked at H2 boundaries (the KB's own authoring rule) and ranked
  with field-weighted BM25 (title ×3, tags ×2, section ×2, body ×1), light stemming and a
  support-domain synonym map. There is no embedding provider, results are deterministic, and the
  index is small and held in memory on every replica. `{{STORE_NAME}}`-style placeholders are
  filled from configuration. `_eval/` is excluded, and `legal/` is marked agent-reference-only.
  `Retriever` is a protocol, so a vector or hybrid retriever can replace it.

## 6. Production engineering

| Concern | Implementation |
|---|---|
| Layering | Routers (HTTP only) → services (business rules) → repositories (all SQL). The agent tier talks HTTP only |
| AuthN/Z | HS256 JWT (`iss`, `aud`, `exp`, `jti` required). Roles customer / agent (delegated) / staff. Scope per endpoint. Ownership enforced in services |
| Sensitive data | Masked email; payment methods as brand + last4 only (the schema can't hold a PAN); `processor_ref` never exposed; traces store redacted args and shape-only response summaries |
| Errors | One envelope `{error: {code, message, details, request_id}}`; unexpected exceptions return a generic 500 and are logged server-side |
| Correlation | `X-Request-ID` accepted or generated, returned, bound to every log line, forwarded on tool calls |
| Logging | structlog JSON (console in dev) |
| Metrics | Prometheus: HTTP rate and latency by route template, agent runs by status, tool calls by outcome, LLM requests and tokens |
| Idempotency | `Idempotency-Key` required on transactional POSTs. Stored in the same transaction as the business write; replays return the original response with `Idempotent-Replayed: true`; key reuse with a different body → 422 |
| Concurrency | `SELECT … FOR UPDATE` on the order row; DB unique indexes enforce one refund per order (REF-003) and one delay credit per order (DELAY-005); a test fires 4 concurrent refunds and gets exactly 1 |
| Audit | `audit_logs` row for every write and every sensitive read, atomic with the write; denied attempts audited in an independent transaction so they survive the rollback |
| Rate limiting | Fixed window per principal (chat 20/min, API 300/min) and per IP for auth (10/min). Redis-backed when `REDIS_URL` is set (shared across replicas), in-memory otherwise. Fails open if Redis is down |
| Resilience | LLM: SDK retries + timeout + circuit breaker, with server-side refusal fallback (`fallbacks: "default"`). Tool API: timeouts, backoff retries for safe requests, circuit breaker. An LLM outage degrades to an apology plus a human-handoff ticket |
| Horizontal scale | Stateless app; conversation, run and action state in Postgres; LangGraph compiled once with no checkpointer; single-flight per session via a conditional `UPDATE` |
| DB | SQLAlchemy 2 async + asyncpg; statement timeout; pool pre-ping; Alembic migrations (`alembic check` reports no drift) |

## 7. LLM usage (Claude via the official Anthropic SDK)

* Model: `claude-opus-5-5` for both the agent and the classifier (configurable per role). Effort is
  `medium` for the agent and `low` for classification. Adaptive thinking stays on (Opus 5.5 can't
  disable it), and no sampling parameters are sent.
* **Prompt caching:** the system prompt and the 28 tool definitions are frozen and deterministic,
  forming a cached prefix (explicit breakpoint on the system block plus top-level auto-caching for
  the growing tool loop). Per-run context (customer, date, intent, guardrail flags, pending action)
  is sent as a mid-conversation `role: "system"` message, so it never invalidates the prefix and
  carries operator authority the customer can't forge.
* Within a run the assistant content, thinking blocks included, is appended back unchanged.
  Across runs only plain text turns are replayed.
* `tool_choice` stays `auto` (forced tool choice is rejected on Opus 5.5); strict tool schemas
  guarantee valid arguments.
* The server-side refusal fallback beta is enabled (`LLM_REFUSAL_FALLBACK=false` turns it off).

## 8. Decisions and trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| Agent calls Tool APIs over HTTP (in-process by default) | One enforced contract; the auth, validation, audit and rate limits apply to the agent too; tiers can be split later with one env var | A few ms of serialization per tool call |
| Policy logic in a Python engine, not the SQL views | Spec: business logic in services. It is testable as pure functions, covers rules the views can't (non-returnable lines, holiday window, lost packages) and is parity-checked against the view | Two encodings to keep aligned (guarded by the parity script) |
| Change-of-mind refunds go through a return first | KB eval case 1 ("start return; refund on receipt") and REF-005 | A refund isn't instant for change of mind (by policy) |
| Tax refunded with the item | PAY-005 is explicit. Legacy `_DB` refund rows exclude tax (e.g. the queued $1,020 laptop) | New refunds differ from historical rows by the item tax |
| BM25 instead of embeddings | Small, curated, retrieval-optimized corpus; deterministic; no extra provider | Weaker on paraphrase-heavy queries; swappable |
| Deterministic yes/no confirmation | The LLM can't fabricate consent | Ambiguous replies ("yes, but…") go to the model rather than confirming |
| No LangGraph checkpointer | State lives in our tables for observability and multi-replica serving | No mid-run resume after a crash (the run is marked failed and the slot released) |

## 9. Known gaps / next steps

* Streaming responses (SSE) for the chat endpoint.
* A warehouse/staff endpoint to mark returns received (tests set it directly in the DB).
* Photo upload for claims (claims are opened as `awaiting_photos`).
* Customer identity is order-number + email (ACCT-001). An OIDC/SSO provider would replace
  `POST /auth/token` in production.
* OpenTelemetry export; today tracing is the persisted run/step model plus correlation IDs.
