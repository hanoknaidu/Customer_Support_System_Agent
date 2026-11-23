import { useCallback, useEffect, useRef, useState } from "react";
import { MockChatClient } from "./api/mockChatClient";
import { MOCK_CUSTOMER } from "./api/mockData";
import { ChatWindow } from "./components/ChatWindow";
import { ComposeIcon, SidebarIcon } from "./components/Icons";
import { PromptBar, type PromptBarHandle } from "./components/PromptBar";
import { Sidebar } from "./components/Sidebar";
import { useChat } from "./state/useChat";
import type { ConversationId } from "./types";

// Phase 2 swaps this for the HTTP client; nothing else in the UI changes.
const client = new MockChatClient();
const customer = MOCK_CUSTOMER;

const NARROW_QUERY = "(max-width: 767px)";
const isNarrow = () => window.matchMedia(NARROW_QUERY).matches;

export default function App() {
  const chat = useChat(client, customer);
  const [sidebarOpen, setSidebarOpen] = useState(() => !isNarrow());
  const prompt = useRef<PromptBarHandle>(null);
  const active = chat.activeConversation;

  // Crossing the breakpoint resets the sidebar to that layout's default.
  useEffect(() => {
    const mq = window.matchMedia(NARROW_QUERY);
    const onChange = () => setSidebarOpen(!mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  useEffect(() => {
    if (!sidebarOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && isNarrow() && setSidebarOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [sidebarOpen]);

  // Move focus to the prompt when the conversation changes, but not on phones, where it would pop
  // up the keyboard over the conversation the customer just opened.
  useEffect(() => {
    if (!isNarrow()) prompt.current?.focus();
  }, [active?.conversationId]);

  const afterNavigate = () => isNarrow() && setSidebarOpen(false);

  const newChat = () => {
    chat.selectConversation(null);
    afterNavigate();
    if (!isNarrow()) prompt.current?.focus();
  };

  const select = (id: ConversationId) => {
    chat.selectConversation(id);
    afterNavigate();
  };

  const { stopReply, retryReply } = chat;
  const pendingTurn = active?.turns.find((t) => t.ai.status === "pending");
  const stop = useCallback(() => {
    if (active && pendingTurn) stopReply(active.conversationId, pendingTurn.turnId);
  }, [active, pendingTurn, stopReply]);

  const activeId = active?.conversationId;
  const retry = useCallback((turnId: string) => activeId && retryReply(activeId, turnId), [activeId, retryReply]);

  return (
    <div className="app" data-sidebar={sidebarOpen ? "open" : "closed"}>
      <Sidebar
        conversations={chat.conversations}
        activeConversationId={active?.conversationId ?? null}
        customer={customer}
        onNewChat={newChat}
        onSelect={select}
        onDelete={chat.deleteConversation}
        onClose={() => setSidebarOpen(false)}
      />
      <div className="scrim" aria-hidden="true" onClick={() => setSidebarOpen(false)} />

      <main className="main">
        <header className="topbar">
          <div className="topbar__tools">
            <button type="button" className="icon-button" onClick={() => setSidebarOpen(true)} aria-label="Open sidebar">
              <SidebarIcon />
            </button>
            <button type="button" className="icon-button" onClick={newChat} aria-label="New chat">
              <ComposeIcon />
            </button>
          </div>
          <p className="topbar__title" title={active?.title}>
            {active?.title ?? "Customer support"}
          </p>
        </header>

        <ChatWindow
          conversation={active}
          customerFirstName={customer.name.split(" ")[0]}
          onRetry={retry}
          onAsk={chat.sendMessage}
        />

        <div className="composer">
          <PromptBar ref={prompt} isReplying={chat.isReplying} onSend={chat.sendMessage} onStop={stop} />
          <p className="composer__note">Simulated replies. Nothing here changes a real order.</p>
        </div>
      </main>
    </div>
  );
}
