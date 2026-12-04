# API Prioritization & Tool Consolidation Assessment

> Scope: assessment only. No tools are converted in this phase. Companion to
> [API_DESIGN.md](API_DESIGN.md).
>
> **Update 2026-11-26:** implemented as **13 tools** (12 API + 1 retrieval), not 9. `propose_action` became
> four flat tools and `escalate_to_human` stayed separate, so the schemas work on every provider. See
> [AGENT_DESIGN.md §6](AGENT_DESIGN.md).

## 1. Summary

* **48 APIs** are in scope: 33 Tool APIs (business), 13 Agentic APIs (orchestration), and 2 public
  platform probes (`/healthz` and `/readyz`; `/metrics` is excluded from the schema).
* Only the **33 Tool APIs** can become agent tools. The other 15 are the agent's own runtime, the
  staff back office, or infrastructure. Exposing them to the LLM would be a security problem, not a
  feature. They are still essential, so they are graded on operational importance and marked **Not a tool**.
* Of the 33 Tool APIs: **18 P1, 9 P2, 6 P3**.
* The 26 P1 + P2 APIs that can be exposed (all of them except `POST /auth/token`) can be served by **9 consolidated tools** (6 P1 + 3 P2). The registry today
  has **28 tools**, and their schemas are about 15.7k characters (roughly 4k input tokens) on every
  model call. Nine tools should cut that by roughly 60–70%. Tools are also easier to pick correctly
  when there are fewer of them that don't overlap.
* **No REST API is removed or changed.** Consolidation happens only in the tool layer: one tool
  fans out to one or more existing endpoints. Auth, ownership checks, audit logging and rate limits
  stay exactly where they are.

## 2. Prioritization criteria

| Priority | Meaning | Test |
|---|---|---|
| **P1** | Needed to resolve the highest-volume intents (where is my order, delays, refunds, returns, cancellations, damaged/wrong/missing items, policy questions, escalation) | Without it, a top-10 intent can't be resolved end-to-end |
| **P2** | Real but lower-volume needs (billing, account/store credit, ticket follow-up, product/warranty questions) | Improves resolution rate. The agent can fall back to a ticket without it |
| **P3** | Rare, redundant with a P1/P2 API, or a staff/browse convenience | Backlog. Add only if transcripts show demand |

Volume is ranked from the 25 intents in [intent.py](../backend/app/harness/intent.py) and typical
e-commerce support mix. WISMO (where is my order) and refunds/returns dominate. **Validate this
against production `runs.intent` counts once traffic exists** (the data is already recorded per run).

## 3. Assessment of all 48 APIs

### 3.1 Tool APIs (33). Candidates for tools

| # | API | Priority | Rationale | Consolidated tool |
|---|---|---|---|---|
| 1 | `GET /customers/{id}/orders` | **P1** | The customer rarely knows the order number, so the agent needs this to resolve "my order" | `find_orders` |
| 2 | `GET /orders/{id}` | **P1** | Base context for almost every order conversation | `get_order` |
| 3 | `GET /orders/{id}/status` | **P1** | WISMO, the #1 intent. Gives status meaning and next step (ORD-005) | `get_order` (default) |
| 4 | `GET /orders/{id}/tracking` | **P1** | WISMO, split shipments, lost/stolen claims | `get_order` (`include=tracking`) |
| 5 | `GET /orders/{id}/delivery-estimate` | **P1** | Delay questions. Also the source of delay-credit eligibility (DELAY-001/002) | `get_order` (`include=tracking`) + `check_eligibility` |
| 6 | `GET /orders/{id}/items` | **P1** | `order_item_id` is needed for returns and damaged/wrong/missing claims | `get_order` (default) |
| 7 | `GET /orders/{id}/refund-eligibility` | **P1** | Core refund decision, with policy IDs | `check_eligibility(action=refund)` |
| 8 | `GET /orders/{id}/return-eligibility` | **P1** | Core return decision, per line | `check_eligibility(action=return)` |
| 9 | `GET /orders/{id}/cancellation-eligibility` | **P1** | Cancellation is high volume before shipment | `check_eligibility(action=cancel)` |
| 10 | `GET /orders/{id}/refunds` | **P1** | "Where is my refund" / "why was it rejected" | `get_order` (`include=after_sales`) |
| 11 | `GET /orders/{id}/returns` | **P1** | RMA status follow-ups | `get_order` (`include=after_sales`) |
| 12 | `POST /orders/{id}/refunds` | **P1** | Resolution action (proposed, then confirmed) | `propose_action(type=refund)` |
| 13 | `POST /orders/{id}/returns` | **P1** | Resolution action | `propose_action(type=return)` |
| 14 | `POST /orders/{id}/cancellation` | **P1** | Resolution action | `propose_action(type=cancel)` |
| 15 | `POST /orders/{id}/delay-credits` | **P1** | Resolution for the delay intent (DELAY-001) | `propose_action(type=delay_credit)` |
| 16 | `GET /kb/search` | **P1** | Every policy answer and citation depends on it | `search_policies` |
| 17 | `POST /support-tickets` | **P1** | Escalation, damaged/wrong/missing claims, repeat-contact handling (ESC-005). It's also the safety net for everything the agent can't do | `create_ticket(kind=ticket\|claim\|escalation)` |
| 18 | `POST /auth/token` | **P1** (not a tool) | Customer identity gate (ACCT-001). Used by the frontend, never by the LLM | — |
| 19 | `GET /orders/{id}/payment` | **P2** | Billing intent: double charge, decline, dispute. Audited read, so fetch only on request | `get_order` (`include=payment`) |
| 20 | `GET /orders/{id}/invoice` | **P2** | Receipt requests (PAY-006). Audited read | `get_order` (`include=invoice`) |
| 21 | `GET /customers/{id}/account` | **P2** | Store credit and payment methods (account intent) | `get_account` |
| 22 | `GET /customers/{id}` | **P2** | Loyalty tier and account status. Rarely asked directly. Better injected into the system prompt once per session than called as a tool | `get_account` |
| 23 | `GET /customers/{id}/tickets` | **P2** | "Any update on my case?" follow-ups | `get_tickets` |
| 24 | `GET /support-tickets/{ticket_number}` | **P2** | Same follow-up when the customer quotes a ticket number | `get_tickets(ticket_number=)` |
| 25 | `GET /kb/articles/{policy_id}` | **P2** | Needed only when a search snippet is too short | `search_policies(policy_id=)` |
| 26 | `GET /products/{sku}` | **P2** | Warranty and return rules for an item, specs, stock | `search_products(sku=)` |
| 27 | `GET /products` | **P2** | Pre-sales and product questions. Low volume in a support channel | `search_products` |
| 28 | `GET /orders/{id}/history` | **P3** | Redundant with status + tracking for customer questions. Useful only in disputes | backlog (could become `get_order` `include=history`) |
| 29 | `GET /customers/{id}/addresses` | **P3** | Audited PII. Address change (`modify_order`) has no write API, so reading addresses resolves nothing | backlog |
| 30 | `GET /products/categories` | **P3** | Browse/navigation. `search_products` takes `category` already | backlog |
| 31 | `GET /kb/articles` | **P3** | Index listing. Search covers it | backlog |
| 32 | `GET /approvals` | **P3** (staff only) | Back-office queue. Must never be an agent tool | — |
| 33 | `POST /approvals/{id}/decision` | **P3** (staff only) | Human-in-the-loop control. Giving it to the agent would defeat the $100 limit | — |

> #18 and #32–33 are listed for completeness. They are Tool-API-tier endpoints but are
> **never** agent tools (identity and human approval must stay outside the model).

### 3.2 Agentic and platform APIs (15). Not tools, graded on operational importance

| # | API | Ops priority | Notes |
|---|---|---|---|
| 34 | `POST /agent/chat` | P1 | The product |
| 35 | `POST /agent/sessions/{s}/actions/{a}/confirm` | P1 | The only path that executes money-moving actions. It must stay outside the LLM |
| 36 | `POST /agent/sessions/{s}/actions/{a}/decline` | P1 | Counterpart to confirm |
| 37 | `GET /agent/sessions/{s}` | P2 | Frontend reload: pending actions, active run |
| 38 | `GET /agent/sessions/{s}/messages` | P2 | Chat history on reload |
| 39 | `GET /agent/sessions/{s}/actions` | P2 | Pending-action buttons. Overlaps #37 |
| 40 | `GET /agent/health` | P2 | Dependency and circuit-breaker visibility |
| 41 | `GET /healthz` | P1 | Liveness probe |
| 42 | `GET /readyz` | P1 | Readiness probe |
| 43 | `GET /agent/runs/{r}/trace` | P2 | One-call debugging view. Supersedes #45–47 |
| 44 | `GET /agent/sessions/{s}/traces` | P3 | Session-wide debugging |
| 45 | `GET /agent/runs/{r}` | P3 | Subset of #43 |
| 46 | `GET /agent/runs/{r}/steps` | P3 | Subset of #43 |
| 47 | `GET /agent/runs/{r}/tools` | P3 | Subset of #43 |
| 48 | `GET /agent/tools` | P3 | Introspection. Update it to return the new 9-tool catalog |

**Possible later cleanup (not required now):** #45–47 duplicate #43, and #39 overlaps #37. They
can stay as cheap read endpoints, but nothing new should be built on them.

## 4. Proposed tool set (next phase)

| Tool | Pri | Backing APIs | Key args | Replaces today's tools |
|---|---|---|---|---|
| `find_orders` | P1 | #1 | `status?`, `placed_from?`, `placed_to?`, `page?` | `list_customer_orders` |
| `get_order` | P1 | #2, #3, #6 (default); #4, #5 (`tracking`); #10, #11 (`after_sales`); #19 (`payment`); #20 (`invoice`) | `order_number`, `include: [tracking, after_sales, payment, invoice]` | 10 tools: details, status, items, tracking, delivery_estimate, refunds, returns, payment, invoice, history |
| `check_eligibility` | P1 | #7, #8, #9, #5 | `order_number`, `action: refund\|return\|cancel\|delay_credit`, `reason?` | 3 eligibility tools (+ delay check) |
| `propose_action` | P1 | #12–15 (run only after `/confirm`) | discriminated union on `type`, with per-type fields (`order_item_ids`, `reason`, `amount`…) | 4 `propose_*` tools |
| `create_ticket` | P1 | #17 | `kind: ticket\|claim\|escalation`, `order_number?`, `category`, `summary`, claim fields | `create_support_ticket`, `escalate_to_human` |
| `search_policies` | P1 | #16, #25 | `query` **or** `policy_id`, `category?` | `search_knowledge_base`, `get_policy_article` |
| `get_account` | P2 | #21, #22 | none | `get_customer_profile`, `get_account_summary` |
| `get_tickets` | P2 | #23, #24 | `ticket_number?` | `list_support_tickets` |
| `search_products` | P2 | #27, #26 | `query` **or** `sku`, `category?`, `in_stock?` | `search_products`, `get_product` |

**Result: 28 → 9 tools. The 33 business APIs are unchanged, and every top-volume intent is covered
by at most 3 tool calls** (e.g. a refund: `get_order`, then `check_eligibility`, then `propose_action`).

Dropped from the model's view: `get_customer_addresses`, `get_order_history`, which are P3.

### 4.1 Intent coverage check

| Intent(s) | Tools |
|---|---|
| order_status, order_tracking, delivery_problem | `find_orders`, `get_order(+tracking)`, `create_ticket(claim)` |
| delay_compensation | `get_order(+tracking)`, `check_eligibility(delay_credit)`, `propose_action` |
| refund_inquiry / request / status | `check_eligibility(refund)`, `propose_action`, `get_order(+after_sales)` |
| return_inquiry / request | `check_eligibility(return)`, `propose_action` |
| cancellation | `check_eligibility(cancel)`, `propose_action` |
| damaged_or_defective, wrong_item, missing_item | `get_order`, `create_ticket(claim)`, `check_eligibility` |
| billing_payment | `get_order(+payment\|invoice)`, `search_policies` |
| policy_question, warranty, promotions, privacy_request | `search_policies` (+ `search_products(sku)` for warranty) |
| account | `get_account` |
| escalation_request, complaint | `create_ticket(escalation)`, `get_tickets` |
| modify_order | `search_policies` + `create_ticket`. **Gap:** there is no modify/address-change API. Build one only if volume justifies it (P3 backlog) |
| product_question | `search_products` |

## 5. Design rules and risks for the consolidation phase

1. **Opt-in `include` for audited reads.** Payment and invoice reads are audited and contain
   sensitive data. `get_order` must call them only when they're named in `include`, never by
   default, so the audit trail still reflects real need.
2. **Response size.** Combining sections must not bloat tool results, which also cost tokens. Keep the
   existing `compact=` summarizers (tracking, orders, KB) and return only the requested sections.
3. **`propose_action` schema clarity.** Use a `oneOf` discriminated on `type` with strict
   per-type fields. It still produces a *pending action only*. Execution stays on the
   deterministic `/confirm` path, so the safety model doesn't change.
4. **Partial failure.** If one fan-out call fails (e.g. tracking times out), return the sections that
   succeeded and an `errors` entry per section instead of failing the whole tool.
5. **Prompt caching.** A small, stable tool list caches well. Keep the tool definitions byte-stable
   between deploys so cache hits survive.
6. **Measure before and after.** Compare token usage per run (already recorded on `runs`) and
   tool-selection accuracy on the integration eval set
   ([test_agent.py](../backend/tests/integration/test_agent.py)) for the 28-tool and 9-tool catalogs
   before switching over.

## 6. P3 backlog: triggers for promotion

| Item | Promote when |
|---|---|
| `get_order include=history` | Dispute or "why did my status change" transcripts appear regularly |
| Addresses read + an address-change write API | `modify_order` becomes a top-10 intent |
| Product categories | A pre-sales/browse use case is added to the chat |
| Run sub-resource APIs (#45–47) | Never as tools. Consider deprecating in favor of `/runs/{id}/trace` |
