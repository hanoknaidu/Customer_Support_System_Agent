# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Delegated ("any suitable technology, such as HTML, CSS, or React"). Chosen: React + TypeScript on Vite,
plain CSS, no UI kit, in `frontend/`. Reason: the chat needs keyed, multi-conversation state that
React reducers handle cleanly, and the stack adds no runtime dependencies beyond React itself.

## Users

Online shoppers contacting a store's support. They arrive with a specific problem (where is my order,
a refund, a return, a cancellation, a late, damaged or wrong item, billing) and want it resolved in a
few turns. Customer-facing only. Internal staff tooling (traces, tool calls, run IDs) is not in this
surface.

## Product Purpose

A chat assistant that answers support questions from the store's policy knowledge base (`_KB/`) and
order data (`_DB/`), and proposes actions (refunds, returns, cancellations, credits) that run only after
the customer confirms. Success means the customer's issue is resolved, or correctly handed off to a
human, without the customer repeating themselves.

## Positioning

The agent works from real policy IDs and order facts and requires the customer to confirm any action
that moves money. The interface should make that feel trustworthy, not flashy.

## Operating Context

- Delivery is phased: Phase 1 (this) is the frontend only, with mock data. Phase 2 adds the backend APIs
  it still needs. Phase 3 adds agent orchestration (harness, agents, tools).
- Backend contract to align with (see `docs/API_DESIGN.md`, `backend/app/schemas/agent.py`):
  `POST /agent/chat {customer_id, session_id?, message}`. `session_id` matches `^[A-Za-z0-9_-]{6,64}$`,
  `message` is at most 4000 chars, and `message_id`s are UUIDs. One run per session at a time
  (`409 SESSION_BUSY`).
- Identity in Phase 1: a hard-coded mock signed-in customer (CUST1001 Jordan Lee from the eval fixtures),
  with no sign-in screen. Real sign-in (ACCT-001: order number + checkout email) comes in Phase 2.

## Capabilities and Constraints

- Sidebar with conversation history, a chat window with multi-turn conversations, and a prompt bar.
- Each conversation has a unique Conversation ID. Its title is generated from the first user question.
- A conversation is an ordered list of turns. Each turn holds one human message and one AI response,
  and each message has its own Message ID.
- Previous turns are kept so they can be passed to the agent as context.
- Persistence: browser localStorage, seeded with mock conversations on first load.
- **Out of scope:** document and file uploads (explicitly excluded). No attachment affordance at all.
- Brand: unbranded. The store name is a single config value, so a brand can be added later.

## Evidence on Hand

- Policy KB articles and policy IDs in `_KB/`, and eval fixture customers and orders in the README.
  Mock replies may reference these.
- No testimonials, metrics or brand assets exist. Do not fabricate any.

## Product Principles

1. Get the shopper to resolution with the fewest turns. Conversation comes first, and the chrome stays
   out of the way.
2. Never imply an action has happened when it has only been proposed.
3. Keep the frontend contract aligned with the backend, so Phase 2 swaps the mock for the real client
   without changing the UI.
4. Use familiar chat conventions over novelty. Shoppers already know how chat apps work.
