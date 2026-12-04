import { forwardRef, useImperativeHandle, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { MAX_MESSAGE_LENGTH } from "../api/chatClient";
import { ArrowUpIcon, StopIcon } from "./Icons";

interface PromptBarProps {
  isReplying: boolean;
  /** False while the conversation's history is still loading: typing is fine, sending waits. */
  canSubmit?: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
}

export interface PromptBarHandle {
  focus: () => void;
}

const MAX_HEIGHT_PX = 200;
const COUNTER_FROM = MAX_MESSAGE_LENGTH - 500;

/** Text-only prompt bar: Enter sends, Shift+Enter adds a line. File uploads are out of scope. */
export const PromptBar = forwardRef<PromptBarHandle, PromptBarProps>(function PromptBar(
  { isReplying, canSubmit = true, onSend, onStop },
  ref,
) {
  const [value, setValue] = useState("");
  const textarea = useRef<HTMLTextAreaElement>(null);
  useImperativeHandle(ref, () => ({ focus: () => textarea.current?.focus() }), []);

  // Grow with the content up to a cap, then scroll inside.
  useLayoutEffect(() => {
    const el = textarea.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT_PX)}px`;
  }, [value]);

  const canSend = value.trim().length > 0 && !isReplying && canSubmit;

  const submit = () => {
    if (!canSend) return;
    onSend(value);
    setValue("");
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit();
    }
  };

  return (
    <form
      className="prompt"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <label htmlFor="prompt-input" className="sr-only">
        Message the support assistant
      </label>
      <textarea
        id="prompt-input"
        ref={textarea}
        className="prompt__input"
        rows={1}
        placeholder="Ask about an order, return or refund"
        value={value}
        maxLength={MAX_MESSAGE_LENGTH}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={onKeyDown}
        autoComplete="off"
        aria-describedby={value.length >= COUNTER_FROM ? "prompt-count" : undefined}
      />
      <div className="prompt__actions">
        {value.length >= COUNTER_FROM && (
          <span id="prompt-count" className="prompt__count" data-full={value.length >= MAX_MESSAGE_LENGTH || undefined}>
            {value.length.toLocaleString()} / {MAX_MESSAGE_LENGTH.toLocaleString()}
          </span>
        )}
        {isReplying ? (
          <button type="button" className="send-button send-button--stop" onClick={onStop} aria-label="Stop reply">
            <StopIcon />
          </button>
        ) : (
          <button type="submit" className="send-button" disabled={!canSend} aria-label="Send message">
            <ArrowUpIcon />
          </button>
        )}
      </div>
    </form>
  );
});
