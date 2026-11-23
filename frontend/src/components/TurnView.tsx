import { memo, useEffect, useRef, useState } from "react";
import type { Message, Turn, TurnId } from "../types";
import { CheckIcon, CopyIcon, RetryIcon } from "./Icons";
import { RichText } from "./RichText";

interface TurnViewProps {
  turn: Turn;
  onRetry: (turnId: TurnId) => void;
}

/** One turn: the customer's message, then the assistant's response to it. */
export const TurnView = memo(function TurnView({ turn, onRetry }: TurnViewProps) {
  return (
    <article className="turn" data-turn-id={turn.turnId}>
      <div className="message message--human" data-message-id={turn.human.messageId}>
        <h3 className="sr-only">You said:</h3>
        <div className="message__bubble">{turn.human.content}</div>
      </div>
      <AiMessage message={turn.ai} onRetry={() => onRetry(turn.turnId)} />
    </article>
  );
});

function AiMessage({ message, onRetry }: { message: Message; onRetry: () => void }) {
  return (
    <div className="message message--ai" data-message-id={message.messageId} data-status={message.status}>
      <h3 className="sr-only">Assistant said:</h3>

      {message.status === "pending" && (
        <div className="thinking" role="status">
          <span className="sr-only">The assistant is writing a reply</span>
          <span className="thinking__line" />
          <span className="thinking__line" />
          <span className="thinking__line thinking__line--short" />
        </div>
      )}

      {message.status === "complete" && (
        <>
          <div className="message__body">
            <RichText text={message.content} />
          </div>
          {message.citations && message.citations.length > 0 && (
            <div className="sources">
              <span className="sources__label" id={`src-${message.messageId}`}>
                Policies used
              </span>
              <ul className="sources__list" aria-labelledby={`src-${message.messageId}`}>
                {message.citations.map((c) => (
                  <li key={c.policyId} className="source" title={c.title ?? undefined}>
                    <span className="source__id">{c.policyId}</span>
                    {c.title && <span className="source__title">{c.title}</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className="message__actions">
            <CopyButton text={message.content} />
          </div>
        </>
      )}

      {(message.status === "stopped" || message.status === "error") && (
        <div className={`notice notice--${message.status}`} role={message.status === "error" ? "alert" : undefined}>
          <p>
            {message.status === "stopped"
              ? "You stopped this reply."
              : `${message.error ?? "Something went wrong."} Your message was kept, so you can try again.`}
          </p>
          <button type="button" className="text-button text-button--with-icon" onClick={onRetry}>
            <RetryIcon />
            {message.status === "stopped" ? "Regenerate" : "Try again"}
          </button>
        </div>
      )}
    </div>
  );
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text.replace(/\*\*?/g, ""));
      setCopied(true);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // Clipboard unavailable (insecure context or denied); the button simply does nothing.
    }
  };

  return (
    <button type="button" className="icon-button icon-button--small" onClick={copy} aria-label={copied ? "Copied" : "Copy reply"}>
      {copied ? <CheckIcon /> : <CopyIcon />}
    </button>
  );
}
