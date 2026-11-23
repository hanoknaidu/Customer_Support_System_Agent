# Support chat frontend (Phase 1)

A minimal ChatGPT-style customer-support chat UI built with React 19, TypeScript and Vite, styled
with plain CSS. Phase 1 runs entirely in the browser on mock data. The backend's `/agent/chat` is
wired in during Phase 2.

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173
npm test           # unit tests (reducer, titles, context, storage, mock agent)
npm run build      # typecheck + production build into dist/
```

## What it does

- **Sidebar.** Conversation history grouped by recency (Today, Yesterday, Previous 7 days, …), a
  New chat button, delete with inline confirmation, and the signed-in (mock) customer. On screens
  under 768px it becomes a drawer.
- **Chat window.** Multi-turn conversations. Each AI reply shows the KB policies it used (for
  example `REF-001`) and has a copy button. Pending replies show a skeleton. Stopped or failed
  replies can be retried.
- **Prompt bar.** Text only (no file upload, which is out of scope). Enter sends and Shift+Enter
  adds a new line. Stop cancels an in-flight reply, and messages are capped at 4,000 characters to
  match the backend.
- **Persistence.** State is saved to `localStorage` under `support-chat:v1`. On first load two mock
  conversations are seeded. To reset, clear that key in your browser's devtools.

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
- **Context for the agent.** [buildAgentContext](src/lib/context.ts) turns the earlier *completed*
  turns into ordered `user`/`assistant` messages, with an optional `maxTurns` budget. It is sent
  with every request. The mock agent uses it: ask "Where is ORD-100001?", then "Can I return it?",
  and it resolves the order from the earlier turn.

## Structure

```
src/
├── types.ts               domain model
├── lib/                   ids, title generation, agent context builder
├── state/                 chatReducer (pure), storage (localStorage), useChat hook
├── api/
│   ├── chatClient.ts      ChatClient interface + backend wire mapping (the Phase 2 seam)
│   ├── mockChatClient.ts  simulated latency, AbortSignal support
│   ├── mockAgent.ts       keyword-routed replies citing real _KB policy IDs
│   ├── mockData.ts        mock customer CUST1001 and orders from _DB fixtures
│   └── seed.ts            first-load conversations
└── components/            Sidebar, ChatWindow, TurnView, PromptBar, RichText, Icons
```

## Trying the states

| To see | Do |
|---|---|
| Context carry-over | "Where is ORD-100001?", then "Can I return it?" |
| Clarifying question | "I want to return something", then "the dress" |
| One-refund rule | "I want a refund for ORD-100007" |
| Unknown order | "Where is ORD-999999?" |
| Error and retry | include `#fail` in a message |
| Stop | press the stop button while a reply is pending |

## Phase 2 hand-off

Implement `ChatClient` ([src/api/chatClient.ts](src/api/chatClient.ts)) over `POST /api/v1/agent/chat`
and swap it in at the top of [src/App.tsx](src/App.tsx). Nothing else in the UI changes. The open
items are already noted in that file: sign-in (ACCT-001) in place of `MOCK_CUSTOMER`, the
assistant `message_id` in the chat response, loading history through
`GET /agent/sessions/{id}/messages`, and the backend's `cors_allow_origins` for `localhost:5173`.
