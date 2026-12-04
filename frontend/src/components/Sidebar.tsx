import { useState } from "react";
import type { ListStatus } from "../state/chatReducer";
import type { Conversation, ConversationId, Customer } from "../types";
import { CloseIcon, ComposeIcon, RetryIcon, SidebarIcon, SignOutIcon, TrashIcon } from "./Icons";

interface SidebarProps {
  conversations: Conversation[];
  activeConversationId: ConversationId | null;
  customer: Customer;
  listStatus: ListStatus;
  onNewChat: () => void;
  onSelect: (id: ConversationId) => void;
  onDelete: (id: ConversationId) => void;
  onClose: () => void;
  onReloadList: () => void;
  /** Absent in mock mode, where there is no session to end. */
  onSignOut?: () => void;
}

const DAY = 86_400_000;

function groupLabel(iso: string, now: Date): string {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const t = new Date(iso).getTime();
  if (t >= startOfToday) return "Today";
  if (t >= startOfToday - DAY) return "Yesterday";
  if (t >= startOfToday - 7 * DAY) return "Previous 7 days";
  if (t >= startOfToday - 30 * DAY) return "Previous 30 days";
  return "Older";
}

/** Conversations arrive sorted newest first, so groups come out in order too. */
function groupConversations(conversations: Conversation[]) {
  const now = new Date();
  const groups: { label: string; items: Conversation[] }[] = [];
  for (const c of conversations) {
    const label = groupLabel(c.updatedAt, now);
    const last = groups[groups.length - 1];
    if (last?.label === label) last.items.push(c);
    else groups.push({ label, items: [c] });
  }
  return groups;
}

function initials(name: string) {
  return name
    .split(/\s+/)
    .map((p) => p[0])
    .slice(0, 2)
    .join("")
    .toUpperCase();
}

export function Sidebar(props: SidebarProps) {
  const { conversations, activeConversationId, customer, listStatus, onNewChat, onSelect, onDelete, onClose } = props;
  const { onReloadList, onSignOut } = props;
  const [confirmingId, setConfirmingId] = useState<ConversationId | null>(null);
  const groups = groupConversations(conversations);

  return (
    <aside className="sidebar" aria-label="Conversations">
      <div className="sidebar__bar">
        <button type="button" className="icon-button" onClick={onClose} aria-label="Close sidebar">
          <span className="only-wide"><SidebarIcon /></span>
          <span className="only-narrow"><CloseIcon /></span>
        </button>
      </div>

      <button type="button" className="new-chat" onClick={onNewChat}>
        <ComposeIcon />
        <span>New chat</span>
      </button>

      <nav className="history" aria-label="Conversation history">
        {listStatus === "error" && (
          <div className="history__status" role="alert">
            <p>Couldn't load your conversations.</p>
            <button type="button" className="text-button text-button--with-icon" onClick={onReloadList}>
              <RetryIcon />
              Try again
            </button>
          </div>
        )}
        {listStatus === "loading" && groups.length === 0 && (
          <p className="history__empty history__empty--loading" role="status">Loading conversations…</p>
        )}
        {listStatus === "ready" && groups.length === 0 && (
          <p className="history__empty">Your conversations will appear here.</p>
        )}
        {groups.map((group) => (
          <section key={group.label} className="history__group">
            <h2 className="history__label">{group.label}</h2>
            <ul>
              {group.items.map((c) => {
                const isActive = c.conversationId === activeConversationId;
                const isConfirming = c.conversationId === confirmingId;
                return (
                  <li
                    key={c.conversationId}
                    className="history__item"
                    data-active={isActive || undefined}
                    data-confirming={isConfirming || undefined}
                    data-conversation-id={c.conversationId}
                  >
                    {isConfirming ? (
                      <div className="history__confirm" role="group" aria-label={`Delete “${c.title}”?`}>
                        <span className="history__confirm-text">Delete chat?</span>
                        <button
                          type="button"
                          className="text-button text-button--danger"
                          onClick={() => {
                            onDelete(c.conversationId);
                            setConfirmingId(null);
                          }}
                        >
                          Delete
                        </button>
                        <button type="button" className="text-button" autoFocus onClick={() => setConfirmingId(null)}>
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <>
                        <button
                          type="button"
                          className="history__link"
                          aria-current={isActive ? "page" : undefined}
                          onClick={() => onSelect(c.conversationId)}
                          title={c.title}
                        >
                          {c.title}
                        </button>
                        <button
                          type="button"
                          className="icon-button icon-button--small history__delete"
                          aria-label={`Delete “${c.title}”`}
                          onClick={() => setConfirmingId(c.conversationId)}
                        >
                          <TrashIcon />
                        </button>
                      </>
                    )}
                  </li>
                );
              })}
            </ul>
          </section>
        ))}
      </nav>

      <footer className="account">
        <span className="account__avatar" aria-hidden="true">
          {initials(customer.name)}
        </span>
        <span className="account__text">
          <span className="account__name">{customer.name}</span>
          <span className="account__email">{customer.email}</span>
        </span>
        {onSignOut && (
          <button type="button" className="icon-button icon-button--small account__signout" onClick={onSignOut} aria-label="Sign out" title="Sign out">
            <SignOutIcon />
          </button>
        )}
      </footer>
    </aside>
  );
}
