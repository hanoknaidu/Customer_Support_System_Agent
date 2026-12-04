import { useLayoutEffect, useRef } from "react";
import { STARTER_QUESTIONS } from "../api/mockData";
import type { Conversation, ConversationId, TurnId } from "../types";
import { RetryIcon } from "./Icons";
import { TurnView } from "./TurnView";

interface ChatWindowProps {
  conversation: Conversation | null;
  customerFirstName: string;
  onRetry: (turnId: TurnId) => void;
  onRetryLoad: (conversationId: ConversationId) => void;
  onAsk: (question: string) => void;
}

const STICK_TO_BOTTOM_PX = 160;

export function ChatWindow({ conversation, customerFirstName, onRetry, onRetryLoad, onAsk }: ChatWindowProps) {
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
    if (switched || lastTurnCount.current === 0) el.scrollTop = el.scrollHeight; // opened or just loaded
    else if (added || nearBottom) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    lastConversationId.current = conversation?.conversationId ?? null;
    lastTurnCount.current = turns.length;
  }, [conversation?.conversationId, turns.length, last?.ai.status]);

  const announcement = last?.ai.status === "complete" ? last.ai.content.replace(/\*/g, "") : "";

  return (
    <div className="transcript" ref={scroller} data-conversation-id={conversation?.conversationId}>
      <div className="column">
        {conversation?.loadError ? (
          <div className="notice notice--error transcript__notice" role="alert">
            <p>{conversation.loadError} This conversation couldn't be loaded.</p>
            <button type="button" className="text-button text-button--with-icon" onClick={() => onRetryLoad(conversation.conversationId)}>
              <RetryIcon />
              Try again
            </button>
          </div>
        ) : conversation?.needsTurns ? (
          <div className="thinking transcript__loading" role="status">
            <span className="sr-only">Loading conversation</span>
            <span className="thinking__line" />
            <span className="thinking__line" />
            <span className="thinking__line thinking__line--short" />
          </div>
        ) : conversation ? (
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
