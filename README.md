# Agentic Customer Support System

A FastAPI + LangGraph customer-support agent for the **ShopNest** store (`{{STORE_NAME}}` in `_KB`). It
answers from the policy knowledge base (`_KB/`) and the commerce database (`_DB/`, served from
PostgreSQL). Refunds, returns, cancellations and credits happen only after the customer confirms,
and only within the KB's limits.

* **Tool APIs** — business endpoints the agent calls as tools (customers, orders, tracking, payments,
  refund/return/cancellation eligibility, refunds, returns, credits, products, KB, tickets, approvals).
* **Agentic APIs** — what the frontend calls: chat, confirm/decline, sessions, messages, traces, runs,
  steps, tool invocations, health.

Architecture, every endpoint, the confirmation protocol and the design decisions are in
**[docs/API_DESIGN.md](docs/API_DESIGN.md)**. Interactive OpenAPI docs are served at `/docs`.

```
Customer-Support-System/
├── _KB/                   policy knowledge base (80 articles, policy IDs like REF-001)
├── _DB/                   SQLite source schema, seed fixtures, generator, ecommerce.db
├── docs/API_DESIGN.md     architecture + endpoint specification
├── docker-compose.yml     postgres:16, redis:7, migrate job, api
├── frontend/              React chat UI on the Agentic APIs; see frontend/README.md
└── backend/
    ├── app/
    │   ├── api/           routers + dependencies (HTTP only)
    │   │   └── v1/        agent.py (Agentic APIs), auth.py, tools/{customers,orders,catalog}.py
    │   ├── services/      business logic (orders, transactions, support, audit, idempotency)
    │   ├── domain/        policy engine (pure functions) + enums
    │   ├── repositories/  all SQL (SQLAlchemy 2 async)
    │   ├── models/        ORM: 34 commerce tables + agent + platform tables
    │   ├── schemas/       Pydantic v2 request/response models
    │   ├── harness/       the agent harness (docs/AGENT_HARNESS_PLAN.md): LangGraph graph, service,
    │   │   │              prompts, guardrails, intent, actions (confirmation gate), recorder,
    │   │   │              scratchpad, decision log
    │   │   ├── gateway/   model gateway: catalog, router, LangChain chat models (init_chat_model)
    │   │   ├── tools/     tool registry, HTTP client, executor
    │   │   ├── context/   compression: chat history + tool results
    │   │   └── rag/       KB loader, ingestion, hybrid retriever (pgvector + BM25), local embeddings
    │   └── core/          config, logging, errors, security, middleware, rate limit, resilience, redaction
    ├── alembic/           migrations
    ├── scripts/           load_data, verify_policy_parity, issue_token, chat
    └── tests/             unit/ (no external deps) and integration/ (PostgreSQL)
```

## Frontend

A ChatGPT-style support chat UI (sign-in, sidebar history, multi-turn chat streamed over SSE) on the
Agentic APIs. Start the backend on :8000 (below), then:

```bash
cd frontend && npm install && npm run dev   # http://localhost:5173, proxies /api to :8000
```

Sign in with a fixture order and its checkout email, e.g. `ORD-100001` / `jordan.lee@example.com`.
Replies need an LLM key in `backend/.env`; without one the chat says the assistant is unavailable.
`VITE_USE_MOCK=true npm run dev` runs the original in-browser mock instead. See
[frontend/README.md](frontend/README.md).

## Quick start (Docker)

Prerequisite: [Ollama](https://ollama.com) running on the host with the embedding model pulled. The
`migrate` job embeds the knowledge base with it on a fresh database, and the API waits for that job.

```bash
ollama pull nomic-embed-text              # local RAG embeddings (768 dimensions)
cp backend/.env.example backend/.env      # set ANTHROPIC_API_KEY (and a real JWT_SECRET)
docker compose up --build                 # db + redis + migrate/seed + api on http://localhost:8100
```

The `migrate` job runs `alembic upgrade head`, loads `_DB/ecommerce.db` (~81k rows) unless data
already exists, then ingests the KB into the vector index (unchanged chunks are skipped). The database
image is `postgres:16-alpine` with pgvector compiled in (`backend/docker/postgres/Dockerfile`). Host ports are offset (Postgres 5433, Redis 6380, API 8100) to avoid local clashes.

Talk to the agent from a terminal:

```bash
cd backend && uv run python -m scripts.chat --order ORD-100001 --email jordan.lee@example.com [--model gpt-6.2-sol]
```

Without any model credential the Tool APIs work and `/agent/chat` returns `503 AGENT_UNAVAILABLE`
("no enabled model has provider credentials"). With only one provider's key, only that provider's
models appear in `GET /agent/models`. `/agent/health` shows per-provider status.

## Local development (API on the host)

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
docker compose up -d db redis
cd backend
uv sync                                        # creates .venv with runtime + dev deps
cp .env.example .env                           # edit ANTHROPIC_API_KEY, JWT_SECRET
uv run alembic upgrade head
uv run python -m scripts.load_data             # full dataset; --minimal = 11 eval orders only
uv run python -m scripts.ingest_kb             # vector index for RAG (needs Ollama: ollama pull nomic-embed-text)
uv run uvicorn app.main:app --reload --port 8010
```

Data scripts:

| Command | What it does |
|---|---|
| `python -m scripts.load_data [--minimal] [--truncate] [--if-empty]` | Load `_DB` into Postgres. Dates are shifted forward by whole days so "delivered 19 days ago" stays true on the day you load (`--no-shift-dates` to keep them) |
| `python -m scripts.ingest_kb [--rebuild]` | Embed the KB into the vector index (`kb_chunks`). Safe to rerun: only changed chunks are re-embedded |
| `python -m scripts.verify_policy_parity` | Compare the policy engine with `_DB`'s `v_refund_eligibility` view for all 6,011 orders (0 unexpected mismatches) |
| `python -m scripts.issue_token customer CUST1001` / `agent CUST1001 [--write refunds:write]` / `staff 3` | Mint dev tokens for curl/Postman |
| `bash ../_DB/build.sh` | Regenerate the SQLite source (dates relative to the build day) |

## Configuration

All settings are environment variables (see `backend/.env.example` and `app/core/config.py`).

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://support:support@localhost:5433/support` | |
| `REDIS_URL` | unset | Shared rate limiting across replicas; in-memory if unset |
| `JWT_SECRET` | dev value | **Required** in `ENVIRONMENT=production` (startup fails otherwise) |
| `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | unset | A provider's models are offered only when its key is set (Anthropic also accepts `ANTHROPIC_AUTH_TOKEN` or an `ant auth login` profile) |
| `LLM_MODELS` | all 5 catalog models | Comma-separated allow-list: `claude-sonnet-5-5,claude-opus-5-5,claude-haiku-5-5,gpt-6.2-sol,gpt-6-luna` |
| `LLM_DEFAULT_MODEL` | `claude-sonnet-5-5` | Used when the chat request has no `model` |
| `LLM_EFFORT` | `medium` | |
| `LLM_REFUSAL_FALLBACK` | `false` | `true` lets Anthropic re-run a refused request on another model |
| `TOOL_API_BASE_URL` | unset | Unset = in-process transport; set to split agent and tool tiers |
| `AGENT_MAX_ITERATIONS` / `AGENT_MAX_TOOL_CALLS` | 10 / 20 | ReAct loop: model calls and tool calls per message |
| `AGENT_RUN_TIMEOUT_S` / `AGENT_RUN_STALE_AFTER_S` | 180 / 240 | Wall-clock limit per message; the stale value must be higher |
| `KB_EMBEDDING_PROVIDER` / `KB_EMBEDDING_MODEL` | `ollama` / `nomic-embed-text` | Local embeddings for hybrid retrieval, from a local Ollama via LangChain (`ollama pull nomic-embed-text`); `fastembed` = in-process ONNX; `none` = BM25 only |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | docker-compose sets `http://host.docker.internal:11434` |
| `FREE_SHIPPING_THRESHOLD` | "the amount shown at checkout" | Fills `{{FREE_SHIPPING_THRESHOLD}}` in SHIP-001; set the real amount |
| `AGENT_CONFIRMATION_TTL_S` | 900 | Pending-action expiry |
| `REFUND_WINDOW_DAYS` / `AGENT_APPROVAL_LIMIT_CENTS` | 30 / 10000 | Tests assert parity with `_KB` front matter |
| `HOLIDAY_RETURN_EXTENSION` | `true` | RET-008 (Oct 1–Dec 31 purchases returnable to Jan 31) |
| `RATE_LIMIT_CHAT_PER_MINUTE` / `_API_` / `_AUTH_` | 20 / 300 / 10 | |
| `AUTH_DEV_STAFF_LOGIN` | `false` | Dev-only staff login by email; rejected in production |
| `STORE_NAME`, `SUPPORT_EMAIL`, `SUPPORT_PHONE`, `SUPPORT_HOURS`, `SUPPORT_SLA`, `RETURNS_PORTAL_URL` | ShopNest defaults | Fill the KB placeholders |

## Tests

```bash
docker compose up -d db          # integration tests use the support_test database (created by initdb)
cd backend
uv run pytest                    # 230 tests: unit + integration
uv run pytest tests/unit         # no external dependencies
uv run ruff check app tests scripts
```

* **Unit** (no external dependencies): the policy engine against the KB's worked examples,
  guardrails, redaction, tokens and scopes, circuit breaker, rate limiter, KB retrieval quality, KB
  front-matter ↔ config parity, strict-schema and route contract for every tool, and the LangChain
  gateway adapter run offline for Claude and OpenAI through a mock HTTP transport under the real SDKs
  (request shape, caching, reasoning-state replay, fallback beta, error mapping, circuit breaker).
* **Integration** (PostgreSQL, the 11 `_DB` eval orders reloaded per test): every Tool API,
  ownership and scope boundaries, idempotent replay and key reuse, a concurrent double-refund race,
  the return → receive → refund lifecycle, >$100 approval → staff decision, and the full agent
  through `/agent/chat`. The agent tests use a scripted model in place of Claude; the graph,
  guardrails, Tool APIs, Postgres and tracing are all real. They cover dynamic tool selection, a
  refund question not creating actions, confirm/decline, enforced escalation, card-data scrubbing,
  LLM outage, tool failure and session isolation.

`TEST_DATABASE_URL` overrides the test database.

## Sample requests

Customer sign-in (ACCT-001: order number + checkout email):

```bash
curl -s -X POST localhost:8100/api/v1/auth/token -H 'content-type: application/json' \
  -d '{"order_number":"ORD-100001","email":"jordan.lee@example.com"}'
# {"access_token":"eyJ...","token_type":"bearer","expires_in":3600,"role":"customer",
#  "customer_id":"CUST1001","scopes":["agent:chat","agent:read"]}
```

Chat:

```bash
curl -s -X POST localhost:8100/api/v1/agent/chat -H "authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"customer_id":"CUST1001","session_id":"SESSION1001","message":"I want a refund for ORD-100001, I changed my mind"}'
```

Response shape (illustrative; the reply text comes from the model):

```json
{
  "run_id": "5c0f3c4e-…",
  "session_id": "SESSION1001",
  "status": "awaiting_confirmation",
  "reply": "Your dress order ORD-100001 is within our 30-day window (policy REF-001). For a change of mind, the refund is issued once we receive the item: I can start a return now, and you'd get about $64.80 back to your original payment method. Return shipping is at your cost (RET-005). Shall I go ahead?",
  "intent": {"name": "refund_request", "confidence": 0.94, "source": "llm", "order_numbers": ["ORD-100001"]},
  "requires_confirmation": {
    "action_id": "9b1e…", "action_type": "return", "order_number": "ORD-100001",
    "summary": "Start a return for ORD-100001: Linen Summer Dress — Medium x1. Return shipping is at your cost. Once we receive it, the refund of about $64.80 goes to your original payment method.",
    "preview": {"order_number": "ORD-100001", "resolution": "refund", "return_shipping": "customer", "window_ends_on": "2027-01-31"},
    "expires_at": "2026-11-18T17:05:00Z",
    "confirm_url": "/api/v1/agent/sessions/SESSION1001/actions/9b1e…/confirm",
    "decline_url": "/api/v1/agent/sessions/SESSION1001/actions/9b1e…/decline"
  },
  "escalation": null,
  "tools_used": [{"name": "check_refund_eligibility", "outcome": "success", "latency_ms": 41},
                 {"name": "propose_refund", "outcome": "success", "latency_ms": 63}],
  "citations": [{"policy_id": "REF-001", "title": null}, {"policy_id": "REF-002", "title": null},
                {"policy_id": "RET-001", "title": null}, {"policy_id": "RET-005", "title": null}],
  "usage": {"llm_calls": 4, "input_tokens": 3120, "output_tokens": 410, "cache_read_tokens": 21500, "cache_write_tokens": 0},
  "latency_ms": 6210
}
```

Reply `yes` (or call `confirm_url`) to execute it. A second confirmation returns `409 ACTION_NOT_PENDING`.

Inspect what the agent did:

```bash
curl -s localhost:8100/api/v1/agent/runs/$RUN_ID/steps -H "authorization: Bearer $TOKEN"
curl -s localhost:8100/api/v1/agent/sessions/SESSION1001/traces -H "authorization: Bearer $TOKEN"
```

Tool API (agent token, as the agent sees it). This is a real response from the seeded data:

```bash
AGENT=$(cd backend && uv run python -m scripts.issue_token agent CUST1001)
curl -s localhost:8100/api/v1/orders/ORD-100001/refund-eligibility -H "authorization: Bearer $AGENT"
```

```json
{
  "eligible": true, "verdict": "eligible_agent_can_approve", "policy_ids": ["REF-001", "REF-002"],
  "reasons": ["Delivered 19 days ago, within the 30-day window."],
  "next_steps": ["Change of mind: start a return; the refund is issued when the item is received (RET-004)."],
  "agent_can_approve": true, "requires_human_approval": false, "escalate": false,
  "order_number": "ORD-100001", "reason": "change_of_mind",
  "order_value": {"amount_cents": 6000, "currency": "USD", "display": "$60.00"},
  "days_since_delivery": 19, "window_ends_on": "2027-01-31", "holiday_extension_applied": false,
  "requires_return": true, "evidence_required": false, "evidence_on_file": false,
  "estimated_refund": {"items": {"display": "$60.00", "…": "…"}, "tax": {"display": "$4.80", "…": "…"},
                       "shipping": {"display": "$0.00", "…": "…"}, "total": {"amount_cents": 6480, "display": "$64.80", "…": "…"},
                       "method": "original_payment",
                       "notes": ["Tax on refunded items is refunded with them (PAY-005).",
                                 "Change of mind: original shipping is not refunded; return label cost may be deducted (RET-005)."]}
}
```

Transactional write (needs a write scope and an `Idempotency-Key`):

```bash
AGENT_W=$(cd backend && uv run python -m scripts.issue_token agent CUST1004 --write credits:write)
curl -s -X POST localhost:8100/api/v1/orders/ORD-100004/delay-credits \
  -H "authorization: Bearer $AGENT_W" -H "Idempotency-Key: demo-credit-0001"
# 201 {"order_number":"ORD-100004","amount":{"display":"$5.00",…},"reason":"goodwill_delay","policy_id":"DELAY-001",…}
# same key again -> same body + "Idempotent-Replayed: true"; new key -> 422 DELAY_CREDIT_ALREADY_GIVEN
```

Errors always share one envelope:

```json
{"error": {"code": "REFUND_BLOCKED_OPEN_DISPUTE", "message": "A chargeback is open on this order; the store must not also refund it.",
           "request_id": "4452a818…", "details": {"verdict": "blocked_open_dispute", "policy_ids": ["PAY-004"],
           "next_steps": ["Escalate to the disputes team; do not refund."]}}}
```

## Eval fixture customers

| Customer | Email | Orders |
|---|---|---|
| CUST1001 Jordan Lee | jordan.lee@example.com | ORD-100001 (eligible, $60), ORD-100007 (already refunded) |
| CUST1002 Priya Shah | priya.shah@example.com | ORD-100002 (delivered 31 days ago), ORD-100008 (lost in transit) |
| CUST1003 Marcus Chen | marcus.chen@example.com | ORD-100003 ($140 cracked lamp, escalated), ORD-100009 (split shipment), ORD-100011 (open chargeback) |
| CUST1004 Sofia Ramirez | sofia.ramirez@example.com | ORD-100004 (4 days late → $5), ORD-100010 ($1,200 laptop return awaiting approval) |
| CUST1005 Dylan Brooks | dylan.brooks@example.com | ORD-100005 (unshipped $699 phone → cancel) |
| CUST1006 Amara Okafor | amara.okafor@example.com | ORD-100006 (delivered but not received) |

Staff (for `/approvals`): 1 Alex Rivera (limit $100), 2 Jordan Blake ($500), 3 Taylor Brooks ($5,000).
