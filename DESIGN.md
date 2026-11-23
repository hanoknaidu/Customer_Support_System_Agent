---
name: Customer Support Chat
description: A quiet, conversation-first support chat for online shoppers.
colors:
  ink-blue: "oklch(47% 0.165 263)"
  ink-blue-deep: "oklch(41% 0.16 263)"
  ink-blue-wash: "oklch(93.5% 0.035 263)"
  ground: "oklch(100% 0 0)"
  cool-panel: "oklch(97.3% 0.006 255)"
  bubble: "oklch(95.4% 0.009 255)"
  hover: "oklch(93.6% 0.011 255)"
  hairline: "oklch(91% 0.011 255)"
  hairline-strong: "oklch(84% 0.014 255)"
  ink: "oklch(23% 0.022 262)"
  ink-secondary: "oklch(42% 0.022 262)"
  ink-muted: "oklch(50% 0.02 262)"
  alert-red: "oklch(50% 0.18 27)"
  alert-wash: "oklch(96% 0.025 27)"
typography:
  headline:
    fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI Variable Text', 'Segoe UI', system-ui, Roboto, 'Helvetica Neue', Arial, sans-serif"
    fontSize: "1.75rem"
    fontWeight: 600
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  body:
    fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI Variable Text', 'Segoe UI', system-ui, Roboto, 'Helvetica Neue', Arial, sans-serif"
    fontSize: "1rem"
    fontWeight: 400
    lineHeight: 1.6
  title:
    fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI Variable Text', 'Segoe UI', system-ui, Roboto, 'Helvetica Neue', Arial, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 500
    lineHeight: 1.45
  label:
    fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI Variable Text', 'Segoe UI', system-ui, Roboto, 'Helvetica Neue', Arial, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 600
  code:
    fontFamily: "ui-monospace, 'SF Mono', SFMono-Regular, Menlo, Consolas, monospace"
    fontSize: "0.6875rem"
    fontWeight: 500
    fontFeature: "tnum"
rounded:
  sm: "8px"
  md: "10px"
  chip: "12px"
  bubble: "18px"
  prompt: "26px"
  pill: "999px"
spacing:
  xs: "6px"
  sm: "10px"
  md: "16px"
  lg: "24px"
  turn-gap: "28px"
components:
  button-send:
    backgroundColor: "{colors.ink-blue}"
    textColor: "{colors.ground}"
    rounded: "{rounded.pill}"
    size: "36px"
  button-send-hover:
    backgroundColor: "{colors.ink-blue-deep}"
  button-send-disabled:
    backgroundColor: "{colors.hover}"
    textColor: "{colors.ink-muted}"
  button-stop:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.ground}"
    rounded: "{rounded.pill}"
    size: "36px"
  button-text:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink}"
    rounded: "{rounded.pill}"
    padding: "4px 10px"
  button-icon:
    textColor: "{colors.ink-secondary}"
    rounded: "{rounded.sm}"
    size: "36px"
  message-human:
    backgroundColor: "{colors.bubble}"
    textColor: "{colors.ink}"
    rounded: "{rounded.bubble}"
    padding: "10px 16px"
  chip-policy:
    textColor: "{colors.ink-secondary}"
    typography: "{typography.label}"
    rounded: "{rounded.chip}"
    padding: "2px 10px 3px"
  nav-item-active:
    backgroundColor: "{colors.hover}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    padding: "7px 10px"
  input-prompt:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink}"
    rounded: "{rounded.prompt}"
    padding: "10px 10px 10px 20px"
---

# Design System: Customer Support Chat

## Overview

**Creative North Star: "The Quiet Help Desk"**

The interface is a familiar chat app that gets out of the shopper's way. The conversation fills the screen in one centered column, history sits in a cool, recessed sidebar, and the prompt bar floats at the bottom as the only lifted object. Nothing decorates. Every visual decision either helps someone read an answer or tells them what state the conversation is in.

Density is comfortable, not sparse: 16px body text at 1.6 line height, generous gaps between turns, and tight grouping within a turn. The single ink-blue accent is rare on purpose, so the send action and the policy citations under each answer read instantly.

**Key Characteristics:**
- One centered conversation column (46rem) with a 268px sidebar on a cooler neutral
- Customer messages in soft bubbles on the right, assistant answers as plain prose on the left
- Policy-citation chips under each answer, the system's one signature
- System sans in one family; monospace only for policy IDs
- Flat surfaces with hairline borders; the prompt bar is the only shadowed element

## Colors

A restrained, cool-neutral palette with one ink-blue accent.

### Primary
- **Ink Blue** (`ink-blue`): the send button, focus rings, the text caret and the policy IDs in citation chips. Never fills a region.
- **Ink Blue Deep** (`ink-blue-deep`): hover and press state of the send button.
- **Ink Blue Wash** (`ink-blue-wash`): text-selection background only.

### Neutral
- **Ground** (`ground`): the conversation surface.
- **Cool Panel** (`cool-panel`): the sidebar, a second neutral layer a little cooler than the content.
- **Bubble** (`bubble`): customer message bubbles and skeleton lines.
- **Hover** (`hover`): hover and selected rows, the avatar, the disabled send button.
- **Hairline / Hairline Strong** (`hairline`, `hairline-strong`): dividers, chip and starter borders (hairline), and the prompt border and scrollbar thumb (strong).
- **Ink / Ink Secondary / Ink Muted** (`ink`, `ink-secondary`, `ink-muted`): primary text, supporting text, and labels and placeholders. Ink Muted holds at least 4.5:1 on Ground and Cool Panel.

### Semantic
- **Alert Red / Alert Wash** (`alert-red`, `alert-wash`): failed replies and the destructive Delete confirmation, never anything else.

### Named Rules
**The Rare Accent Rule.** Ink blue marks only what you can act on (send, focus) or verify (policy IDs). Avatars, headings and selected rows stay neutral.

## Typography

**Body Font:** the platform system sans (`-apple-system`, `Segoe UI`, `Roboto`…)
**Label/Mono Font:** the platform UI monospace, for policy IDs only

**Character:** one familiar, legible family that reads as the shopper's own device, not a brand voice.

### Hierarchy
- **Headline** (600, 1.75rem, 1.2, -0.02em): the empty-state greeting only.
- **Body** (400, 1rem, 1.6): every message. Assistant prose is capped at 68ch.
- **Title** (500, 0.875rem, 1.45): sidebar rows, New chat, starter questions.
- **Label** (600, 0.75rem): sidebar date groups ("Today", "Yesterday"), the avatar, "Policies used" (500).
- **Code** (500, 0.6875rem, tabular numerals): policy IDs inside chips.

### Named Rules
**The One Family Rule.** No display face. Hierarchy comes from weight and the fixed rem scale (about 1.15 ratio), never from a second family.

## Layout

A two-pane shell: a 268px sidebar and a flexible main pane. The main pane is a 56px top bar, a scrolling transcript, and a pinned composer. The transcript and composer share one centered 46rem column with 24px side padding. Turns are separated by 28px, and the two messages within a turn by 22px. Below 768px the sidebar becomes an off-canvas drawer (at most 86vw) over a scrim, the top bar gains a hairline bottom border and always shows its sidebar and New chat buttons, starter questions stack in one column, and the side padding tightens to 16px and 12px.

## Elevation & Depth

Flat by default. Depth comes from tonal layering: the sidebar sits on Cool Panel, and hover and selection use the Hover tone. There are two shadows. The prompt bar's soft lift (`0 1px 2px` plus a `0 10px 28px -14px` ink-tinted shadow) marks it as the one floating object. The mobile drawer casts an `8px 0 32px -12px` shadow over the scrim.

### Named Rules
**The One Floating Object Rule.** Only the prompt bar (and the mobile drawer while open) is lifted. Messages, chips and cards never cast shadows.

## Shapes

Soft and rounded, scaled by size: 8px for rows and icon buttons, 10px for starter questions and notices, 12px for citation chips (so wrapped titles stay tidy), 18px for message bubbles, 26px for the prompt bar, and full pills for the send button and text buttons. Borders are always 1px hairlines.

## Components

### Buttons
- **Send:** a 36px Ink Blue circle with a white up-arrow, Ink Blue Deep on hover, scaling to 0.94 on press. When disabled it turns Hover with a muted arrow.
- **Stop:** the same circle in Ink with a filled square. It replaces Send while a reply is pending.
- **Text buttons:** a hairline pill on Ground (Try again, Regenerate, Cancel). The destructive variant is a solid Alert Red pill.
- **Icon buttons:** 36px (28px small), transparent, Ink Secondary, with a Hover background on hover.

### Chips
- **Policy citation (signature):** a hairline chip with a mono Ink Blue policy ID followed by the full policy title in Ink Secondary, preceded by a "Policies used" label. Chips wrap and never truncate.

### Inputs / Fields
- **Prompt bar:** a textarea and an action on one row inside the 26px rounded container. It grows to 200px. Its border shifts toward ink blue on focus. A character count appears from 3,500 characters and turns Alert Red at the 4,000 limit.

### Navigation
- **Conversation history:** rows grouped by recency labels. A row is Ink text on transparent, with Hover on hover, focus and selection, and weight 500 when active. A trash button appears on hover or focus (always visible on touch). Delete confirms inline in the row, never in a modal.

### Messages
- **Customer:** a right-aligned Bubble, at most 80% wide, preserving line breaks.
- **Assistant:** left-aligned prose (paragraphs, bullets, bold), fading in over 180ms, with a copy action below.
- **Pending:** three skeleton lines with a slow sweep, not a spinner.
- **Stopped / failed:** an inline notice with a retry pill. Failure uses Alert Wash and Alert Red.

## Do's and Don'ts

### Do:
- **Do** keep every new surface in the single centered 46rem column, with the sidebar on Cool Panel.
- **Do** show which policies an answer used as citation chips, with the ID in mono Ink Blue.
- **Do** use skeleton lines for pending content and inline notices with a retry for failures.
- **Do** confirm destructive actions inline, next to the thing being destroyed.

### Don't:
- **Don't** use Ink Blue on decoration, avatars, headings or selected rows (The Rare Accent Rule).
- **Don't** add shadows to messages, chips or containers (The One Floating Object Rule).
- **Don't** introduce a display or brand typeface. Monospace stays limited to policy IDs.
- **Don't** add an attachment or upload affordance to the prompt bar. File upload is out of scope.
