# Support chat frontend

A minimal ChatGPT-style customer-support chat UI built with React 19, TypeScript and Vite, styled
with plain CSS. It talks to the FastAPI backend's Agentic APIs (`/api/v1/agent/*`, `/api/v1/auth/*`).

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173; /api is proxied to http://localhost:8000
npm test           # unit tests (reducer, titles, context, turns, SSE, HTTP client, auth, mock agent)
npm run build      # typecheck + production build into dist/
```

| Variable | Default | Purpose |
|---|---|---|
| `BACKEND_URL` | `http://localhost:8000` | Where the dev/preview server proxies `/api` |
| `VITE_API_BASE_URL` | same origin | Backend origin for a production build served elsewhere (add the UI origin to the backend's `CORS_ALLOW_ORIGINS`) |
| `VITE_USE_MOCK` | `false` | `true` runs the Phase 1 in-browser mock agent: no backend, no sign-in |

## What it does

- **Sign-in.** Order number + checkout email (`POST /auth/token`, policy ACCT-001), then
  `GET /auth/me` for the name shown in the sidebar. The token is kept in `sessionStorage` and the app
  returns to sign-in when it expires or the backend rejects it.
- **Sidebar.** Conversation history from `GET /agent/sessions`, grouped by recency (Today,
  Yesterday, Previous 7 days, …), a New chat button, delete with inline confirmation
  (`DELETE /agent/sessions/{id}`), the signed-in customer and sign-out. On screens under 768px it
  becomes a drawer.
- **Chat window.** Multi-turn conversations. Each AI reply shows the KB policies it used (for
  example `REF-001`) and has a copy button. Pending replies show a skeleton. Stopped or failed
  replies can be retried.
- **Prompt bar.** Text only (no file upload, which is out of scope). Enter sends and Shift+Enter
  adds a new line. Stop cancels an in-flight reply, and messages are capped at 4,000 characters to
  match the backend.
- **Persistence.** The backend is the source of truth. The list loads on sign-in, and a
  conversation's turns load (`GET /agent/sessions/{id}/messages`) the first time it is opened. A new
  conversation is created (`POST /agent/sessions`, with the client's UUID) on its first message.
- **Streaming.** Each message goes to `POST /agent/chat/stream` and the reply arrives as SSE events
  (`accepted` → `message` → `done`, or `error`). Stop closes the stream, which cancels the run on the
  server; Regenerate retries briefly if the server is still releasing the conversation.

## Data model ([src/types.ts](src/types.ts))

```
Conversation { conversationId, title, createdAt, updatedAt, turns: Turn[] }
Turn         { turnId, human: Message, ai: Message }          // ordered
Message      { messageId, role, content, createdAt, status, citations?, error? }
```

- Every conversation, turn and message gets its own UUID. The IDs already match the backend formats:
  `conversationId` maps to `session_id` and `messageId` maps to `message_id`.
- The title is generated from the first question ([src/lib/title.ts](src/lib/title.ts)). It strips
  greetings and cuts at a word boundary.
- A turn's AI message exists from the moment the question is sent (`status: "pending"`), so a turn
  is never half-formed. Status moves to `complete`, `stopped` or `error`.
- **Rebuilding turns.** [messagesToTurns](src/lib/turns.ts) pairs stored messages back into turns.
  A question that was stopped and then retried with the same text appears once; an unanswered
  question shows as interrupted, with a retry.
- **Context for the agent.** The backend rebuilds history from `session_id`, so the HTTP client does
  not send it. [buildAgentContext](src/lib/context.ts) still feeds the mock agent: ask "Where is
  ORD-100001?", then "Can I return it?", and it resolves the order from the earlier turn.

## Structure

```
src/
├── types.ts               domain model
├── lib/                   ids, title generation, agent context builder, messages → turns
├── state/                 chatReducer (pure), useChat hook
├── api/
│   ├── chatClient.ts      ChatClient interface + backend wire mapping
│   ├── httpChatClient.ts  the backend client: conversations + SSE chat stream
│   ├── http.ts            fetch wrapper, error envelope → ApiError, customer-facing wording
│   ├── sse.ts             SSE parser for POST responses
│   ├── authClient.ts      sign-in, /auth/me, session storage
│   ├── mockChatClient.ts  VITE_USE_MOCK: simulated latency, in-memory conversations
│   ├── mockAgent.ts       keyword-routed replies citing real _KB policy IDs
│   ├── mockData.ts        mock customer CUST1001 and orders from _DB fixtures
│   └── seed.ts            mock-mode conversations
└── components/            SignIn, Sidebar, ChatWindow, TurnView, PromptBar, RichText, Icons
```

## Trying the states (mock mode)

| To see | Do |
|---|---|
| Context carry-over | "Where is ORD-100001?", then "Can I return it?" |
| Clarifying question | "I want to return something", then "the dress" |
| One-refund rule | "I want a refund for ORD-100007" |
| Unknown order | "Where is ORD-999999?" |
| Error and retry | include `#fail` in a message |
| Stop | press the stop button while a reply is pending |

## Model picker

The chip beside Send lists `GET /agent/models` grouped by provider; the choice is saved in
localStorage and sent as `model` from the next message on. Models whose provider has no API key on
the server are shown disabled ("needs API key"). A saved choice the server no longer offers falls
back to the server's default, and if the list fails to load the picker hides and the server default
is used.

## Not wired yet

- Confirm/decline buttons for actions the agent proposes (refunds, returns, cancellations). Replying
  "yes" or "no" confirms or declines by text today.
- Token-by-token streaming. The stream already ignores unknown events, so `delta` events can be added
  in the agent phase without breaking this client.
