import { useLayoutEffect, useRef } from "react";
import { STARTER_QUESTIONS } from "../api/mockData";
import type { Conversation, TurnId } from "../types";
import { TurnView } from "./TurnView";

interface ChatWindowProps {
  conversation: Conversation | null;
  customerFirstName: string;
  onRetry: (turnId: TurnId) => void;
  onAsk: (question: string) => void;
}

const STICK_TO_BOTTOM_PX = 160;

export function ChatWindow({ conversation, customerFirstName, onRetry, onAsk }: ChatWindowProps) {
  const scroller = useRef<HTMLDivElement>(null);
  const turns = conversation?.turns ?? [];
  const last = turns[turns.length - 1];
  const lastConversationId = useRef<string | null>(null);
  const lastTurnCount = useRef(0);

  // Opening a conversation lands on its latest turn. A new question always scrolls into view. A
  // finished reply only follows if the reader is already near the bottom.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const switched = lastConversationId.current !== (conversation?.conversationId ?? null);
    const added = turns.length > lastTurnCount.current;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < STICK_TO_BOTTOM_PX;
    if (switched) el.scrollTop = el.scrollHeight;
    else if (added || nearBottom) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    lastConversationId.current = conversation?.conversationId ?? null;
    lastTurnCount.current = turns.length;
  }, [conversation?.conversationId, turns.length, last?.ai.status]);

  const announcement = last?.ai.status === "complete" ? last.ai.content.replace(/\*/g, "") : "";

  return (
    <div className="transcript" ref={scroller} data-conversation-id={conversation?.conversationId}>
      <div className="column">
        {conversation ? (
          <section aria-label="Conversation" className="turns">
            {turns.map((turn) => (
              <TurnView key={turn.turnId} turn={turn} onRetry={onRetry} />
            ))}
          </section>
        ) : (
          <div className="welcome">
            <h1 className="welcome__title">How can I help, {customerFirstName}?</h1>
            <p className="welcome__lede">Ask about an order, a return, a refund or a delivery.</p>
            <ul className="starters" aria-label="Suggested questions">
              {STARTER_QUESTIONS.map((q) => (
                <li key={q}>
                  <button type="button" className="starter" onClick={() => onAsk(q)}>
                    {q}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
      <div className="sr-only" aria-live="polite">
        {announcement && `Assistant replied: ${announcement}`}
      </div>
    </div>
  );
}
