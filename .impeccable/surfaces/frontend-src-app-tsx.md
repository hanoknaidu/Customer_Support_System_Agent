---
version: 1
slug: "frontend-src-app-tsx"
primary_target: "frontend/src/App.tsx"
related_targets: []
---

# Surface: Support chat (frontend/src/App.tsx)

Mode: Operate. A shopper resolves an order or policy problem over a few chat turns.

Audience/job: online shoppers with one concrete problem (order status, refund, return, cancel, delay, damage, billing). Task: ask, read the answer, follow up, and return to an earlier conversation later. Constraints: Phase 1 runs on mock data and frontend state only, with no file uploads, an unbranded UI and a mock signed-in customer.

## Direction contract

THESIS: A support desk that reads like a familiar chat app. The conversation fills the screen and the chrome steps back. It refuses support-widget clutter: no bot mascots, no floating bubbles, no FAQ card grids.

OWN-WORLD: Light. Content ground is white. The sidebar is a cool tinted neutral (second layer). Ink is near-black and blue-tinted. One ink-blue accent is used only for focus, text selection, the send action, and the policy IDs in citation chips (the signature). Type is the system sans in one family, on a fixed rem scale of about 1.15. Corners are soft (10–14px). Hairline borders, no shadows except the floating prompt bar. Icons are authored 1.5px-stroke SVGs.

STORY: The shopper sees their past conversations, asks a question, sees which store policies the answer used, and continues the thread. Earlier turns stay as context.

FIRST VIEWPORT: Left sidebar (268px) holds New chat, date-grouped history and a customer footer. Right is a centered 46rem column: the empty-state greeting with four starter questions, or the turn list. The prompt bar is pinned bottom-center, and send is the primary action.

FORM: Pinned by the user, so no list position. seed: none (pinned), "a clean, minimalistic UI similar to ChatGPT … a sidebar displaying conversation history, a prompt bar for users to ask questions, and a chat window supporting multi-turn conversations". Signature move: policy-citation chips (REF-001 …) under each AI reply. Motion is limited to a 180ms reply fade-in and a shimmer while the reply is pending.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
