/**
 * A deterministic stand-in for the agent, so the UI can be exercised end to end in Phase 1.
 *
 * It does keyword routing over the customer's message and uses the conversation history the UI
 * passes in. For example, "Can I return it?" after a turn that mentioned ORD-100001 resolves to that
 * order. Replies quote the real KB policy IDs. It never claims an action was carried out.
 */
import type { ContextMessage } from "../lib/context";
import type { Citation, Customer } from "../types";
import { cite, MOCK_ORDERS, type MockOrder } from "./mockData";

export interface MockReply {
  reply: string;
  citations: Citation[];
}

const ORDER_RE = /\bORD-\d{6}\b/gi;

function findOrderNumbers(text: string): string[] {
  return (text.match(ORDER_RE) ?? []).map((o) => o.toUpperCase());
}

type OrderLookup =
  | { kind: "found"; order: MockOrder }
  | { kind: "unknown"; orderNumber: string }
  | { kind: "none" };

/** The order this message is about: named here, implied by item, or carried over from history. */
function resolveOrder(message: string, history: ContextMessage[]): OrderLookup {
  const named = findOrderNumbers(message)[0];
  if (named) {
    const order = MOCK_ORDERS.find((o) => o.orderNumber === named);
    return order ? { kind: "found", order } : { kind: "unknown", orderNumber: named };
  }
  if (/\bdress\b/i.test(message)) return { kind: "found", order: MOCK_ORDERS[0] };
  if (/\b(shoe|shoes|trainers|sneakers)\b/i.test(message)) return { kind: "found", order: MOCK_ORDERS[1] };

  for (let i = history.length - 1; i >= 0; i--) {
    for (const n of findOrderNumbers(history[i].content)) {
      const order = MOCK_ORDERS.find((o) => o.orderNumber === n);
      if (order) return { kind: "found", order };
    }
  }
  return { kind: "none" };
}

function orderList(): string {
  return MOCK_ORDERS.map((o) => `- **${o.orderNumber}**: ${o.item} (${o.total}), ${o.status.toLowerCase()}`).join("\n");
}

function askWhichOrder(task: string): MockReply {
  return {
    reply: `I can help ${task}. Which order is it about? I can see these on your account:\n\n${orderList()}`,
    citations: [],
  };
}

function unknownOrder(orderNumber: string): MockReply {
  return {
    reply: `I couldn't find **${orderNumber}** on your account. Could you check the number in your order confirmation email? These are the orders I can see:\n\n${orderList()}`,
    citations: [],
  };
}

function withOrder(
  message: string,
  history: ContextMessage[],
  task: string,
  fn: (order: MockOrder) => MockReply,
): MockReply {
  const lookup = resolveOrder(message, history);
  if (lookup.kind === "unknown") return unknownOrder(lookup.orderNumber);
  if (lookup.kind === "none") return askWhichOrder(task);
  return fn(lookup.order);
}

const lastAssistant = (history: ContextMessage[]) =>
  [...history].reverse().find((m) => m.role === "assistant")?.content ?? "";

const has = (text: string, re: RegExp) => re.test(text);

export function mockAgentReply(message: string, history: ContextMessage[], customer: Customer): MockReply {
  const text = message.trim();
  const awaitingYesNo = /shall i (go ahead|start|open)/i.test(lastAssistant(history));

  // Answer to "Which order is it about?": re-run the original request with the order now known.
  if (/which order is it about\?/i.test(lastAssistant(history)) && resolveOrder(text, []).kind !== "none") {
    const original = [...history].reverse().find((m) => m.role === "user")?.content ?? "";
    return mockAgentReply(`${original} ${text}`, history.slice(0, -2), customer);
  }

  if (awaitingYesNo && has(text, /^(yes|yeah|yep|sure|ok(ay)?|please( do)?|go ahead|do it|confirm)\b/i)) {
    return {
      reply:
        "This preview isn't connected to the order system yet, so **nothing has been submitted**. Once it is, confirming here will start the request and you'll get a confirmation with the next steps by email.",
      citations: [],
    };
  }
  if (awaitingYesNo && has(text, /^(no|nope|not (now|yet)|don'?t|cancel that)\b/i)) {
    return { reply: "No problem. Nothing has been started. Is there anything else I can help with?", citations: [] };
  }

  if (has(text, /\b(human|real person|representative|someone (else|real)|speak to|talk to)\b/i)) {
    return {
      reply:
        "Of course. I'll hand this conversation to a member of the support team, along with everything we've discussed so you won't need to repeat yourself. You can also reach the team by email or phone during support hours.",
      citations: cite("ESC-001", "CON-001"),
    };
  }

  if (has(text, /^(thanks|thank you|cheers|great|perfect)\b/i)) {
    return { reply: "You're welcome! Is there anything else I can help with today?", citations: [] };
  }
  if (has(text, /^(hi|hello|hey)\b[\s!.,]*$/i)) {
    return {
      reply: `Hi ${customer.name.split(" ")[0]}! I can help with tracking, returns, refunds, cancellations, delivery problems and billing. What can I do for you?`,
      citations: [],
    };
  }

  if (has(text, /\bcancel/i)) {
    return withOrder(text, history, "with a cancellation", (o) => ({
      reply: `**${o.orderNumber}** (${o.item}) has already been delivered, so it can't be cancelled. You can still return it within the 30-day window instead. For a change of mind, return shipping is at your cost.\n\nWould you like me to explain how the return works?`,
      citations: cite("ORD-001", "ORD-003", "RET-005"),
    }));
  }

  if (has(text, /\bhow long\b.*\brefund|\brefunds?\b.*\b(take|timing|how long)\b/i) && findOrderNumbers(text).length === 0) {
    return {
      reply:
        "Refunds go back to your original payment method. After the refund is issued, it usually shows up:\n\n- **Store credit or gift card:** within 2–3 hours\n- **Credit card:** 3–5 business days\n- **Debit card:** up to 10 business days\n\nFor a return, the refund is issued once we've received and inspected the item.",
      citations: cite("REF-004"),
    };
  }

  if (has(text, /\brefund/i) && has(text, /\b(where|status|yet|received|arrived?|show(n|ed)? up|haven'?t|still)\b/i)) {
    return withOrder(text, history, "check on a refund", (o) =>
      o.refunded
        ? {
            reply: `A refund of **${o.refundAmount}** for **${o.orderNumber}** (${o.item}) has already been issued to your original payment method. Card refunds usually take 3–5 business days to appear, or up to 10 for a debit card. If it still hasn't shown up after that, let me know and I'll look into it.`,
            citations: cite("REF-004"),
          }
        : {
            reply: `I don't see a refund on **${o.orderNumber}** (${o.item}) yet. It's within the 30-day refund window, so if you'd like to send it back I can explain how to start a return.`,
            citations: cite("REF-001"),
          },
    );
  }

  if (has(text, /\b(damaged?|broken|crack(ed)?|defective|faulty|wrong (item|size|colou?r)|missing)\b/i)) {
    const wrong = has(text, /\bwrong\b/i);
    return withOrder(text, history, "with a problem item", (o) => ({
      reply: wrong
        ? `I'm sorry you received the wrong item for **${o.orderNumber}**. That's our error, so you can choose between the correct item at no charge or a refund, and the return label is free. We'll need a photo to confirm. Photo upload isn't available in this chat yet, so a support specialist would collect it by email.\n\nShall I open a claim for you?`
        : `I'm sorry your **${o.item}** arrived damaged. Since that's on us, you can choose a replacement or a full refund, with free return shipping. Claims need photos of the item, the damage and the packaging. Photo upload isn't available in this chat yet, so a support specialist would collect them by email.\n\nShall I open a claim for you?`,
      citations: wrong ? cite("DMG-002") : cite("DMG-001", "RET-005"),
    }));
  }

  if (has(text, /\b(return|refund|exchange|send (it|this|them) back)\b/i)) {
    return withOrder(text, history, "with a return", (o) => {
      if (o.refunded) {
        return {
          reply: `**${o.orderNumber}** (${o.item}) has already been refunded (${o.refundAmount}), and each order can only be refunded once. If something else is wrong with it, I can pass it to the support team for review.`,
          citations: cite("REF-003"),
        };
      }
      return {
        reply: `Good news: **${o.orderNumber}** (${o.item}, ${o.total}) was delivered ${o.daysSinceDelivery} days ago, so it's within the 30-day refund window.\n\n- For a change of mind, the refund is issued once we receive the item\n- Return shipping is at your cost unless the item was faulty or wrong\n- The refund goes back to your original payment method\n\nShall I go ahead and start the return?`,
        citations: cite("REF-001", "RET-004", "RET-005"),
      };
    });
  }

  if (has(text, /\b(late|delay(ed)?|taking (too )?long|still (waiting|not here))\b/i)) {
    return {
      reply:
        "I'm sorry for the wait. If an order arrives after the date promised at checkout, you may get a goodwill store credit based on how late it was:\n\n- **0–2 days late:** no credit\n- **3–5 days late:** $5\n- **More than 5 days late:** $15\n\nThere's one credit per order. Tell me the order number and I'll check how late it is.",
      citations: cite("DELAY-001", "DELAY-002"),
    };
  }

  if (has(text, /\b(says|shows|marked) (as )?delivered\b|\b(didn'?t|never|not) (get|receive|arrive)|\bstolen\b/i)) {
    return withOrder(text, history, "find a missing package", (o) => ({
      reply: `I'm sorry **${o.orderNumber}** hasn't turned up. Packages marked delivered are often found within 24–48 hours, so it's worth checking with neighbours, your building's mailroom and any safe spots around your door. If it still hasn't appeared after that, we'll send a replacement or a refund.`,
      citations: cite("SHIP-007"),
    }));
  }

  if (has(text, /\baddress\b/i)) {
    return {
      reply:
        "A shipping address can only be changed **before the order ships**. Both orders on your account have already been delivered, so their addresses can't be changed now. Is this about a new order you're placing?",
      citations: cite("SHIP-005"),
    };
  }

  if (has(text, /\b(charged?|charges|billing|payment|pending|double)\b/i)) {
    return {
      reply:
        "Most double charges are temporary **authorization holds**, not real charges. They usually disappear within 3–10 business days, depending on your bank, and only one charge settles per order. If you see two *settled* charges for the same order, tell me the order number and I'll get the duplicate refunded.",
      citations: cite("PAY-003"),
    };
  }

  if (has(text, /\b(where|track(ing)?|status|when will|arriv|ship(ped|ping)?|my orders?)\b/i)) {
    const lookup = resolveOrder(text, history);
    if (lookup.kind === "unknown") return unknownOrder(lookup.orderNumber);
    if (lookup.kind === "none") {
      return {
        reply: `Here are the orders on your account:\n\n${orderList()}\n\nWhich one would you like to know more about?`,
        citations: cite("SHIP-004"),
      };
    }
    const o = lookup.order;
    return {
      reply: `**${o.orderNumber}** (${o.item}) was delivered ${o.daysSinceDelivery} days ago. If you can't find it, I can help with that too.`,
      citations: cite("SHIP-004"),
    };
  }

  const named = resolveOrder(text, []);
  if (named.kind === "unknown") return unknownOrder(named.orderNumber);
  if (named.kind === "found") {
    const o = named.order;
    return {
      reply: `**${o.orderNumber}** is your ${o.item} (${o.total}), delivered ${o.daysSinceDelivery} days ago. What would you like to do with it?`,
      citations: [],
    };
  }

  return {
    reply:
      "I can help with tracking, returns, refunds, cancellations, damaged or wrong items, delivery delays and billing. Could you tell me a bit more about what's going on, and the order number if you have it?",
    citations: [],
  };
}
