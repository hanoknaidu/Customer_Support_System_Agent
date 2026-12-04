import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { clearSession, loadSession, msUntilExpiry, type AuthSession } from "./api/authClient";
import type { ChatClient } from "./api/chatClient";
import { HttpChatClient } from "./api/httpChatClient";
import { MockChatClient } from "./api/mockChatClient";
import { MOCK_CUSTOMER } from "./api/mockData";
import { ChatWindow } from "./components/ChatWindow";
import { ComposeIcon, SidebarIcon } from "./components/Icons";
import { PromptBar, type PromptBarHandle } from "./components/PromptBar";
import { Sidebar } from "./components/Sidebar";
import { SignIn } from "./components/SignIn";
import { useChat } from "./state/useChat";
import { useModels } from "./state/useModels";
import type { ConversationId, Customer } from "./types";

/** VITE_USE_MOCK=true: the Phase 1 in-browser demo, with no backend and no sign-in. */
const USE_MOCK = import.meta.env.VITE_USE_MOCK === "true";
const SESSION_ENDED = "Your session has ended. Please sign in again.";

const NARROW_QUERY = "(max-width: 767px)";
const isNarrow = () => window.matchMedia(NARROW_QUERY).matches;

export default function App() {
  return USE_MOCK ? <MockApp /> : <AuthenticatedApp />;
}

function MockApp() {
  const client = useMemo(() => new MockChatClient(), []);
  return <ChatApp client={client} customer={MOCK_CUSTOMER} note="Simulated replies. Nothing here changes a real order." />;
}

/** Shows sign-in until the customer has a valid token, then the chat against the backend. */
function AuthenticatedApp() {
  const [session, setSession] = useState<AuthSession | null>(loadSession);
  const [notice, setNotice] = useState<string | null>(null);

  const signOut = useCallback((reason: string | null = null) => {
    clearSession();
    setSession(null);
    setNotice(reason);
  }, []);

  const client = useMemo(
    () => (session ? new HttpChatClient(session.token, () => signOut(SESSION_ENDED)) : null),
    [session, signOut],
  );

  // End the session just before the token expires instead of failing the next request.
  useEffect(() => {
    if (!session) return;
    const timer = window.setTimeout(() => signOut(SESSION_ENDED), msUntilExpiry(session));
    return () => window.clearTimeout(timer);
  }, [session, signOut]);

  if (!session || !client) {
    return (
      <SignIn
        notice={notice}
        onSignedIn={(s) => {
          setNotice(null);
          setSession(s);
        }}
      />
    );
  }
  return (
    <ChatApp
      key={session.token}
      client={client}
      customer={session.customer}
      onSignOut={() => signOut()}
      note="Answers come from an AI assistant. It always asks before it changes an order."
    />
  );
}

interface ChatAppProps {
  client: ChatClient;
  customer: Customer;
  note: string;
  onSignOut?: () => void;
}

function ChatApp({ client, customer, note, onSignOut }: ChatAppProps) {
  const { models, selectedModel, selectModel } = useModels(client);
  const chat = useChat(client, customer, selectedModel);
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
        listStatus={chat.listStatus}
        onNewChat={newChat}
        onSelect={select}
        onDelete={(id) => void chat.deleteConversation(id)}
        onClose={() => setSidebarOpen(false)}
        onReloadList={() => void chat.reloadConversations()}
        onSignOut={onSignOut}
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
          onRetryLoad={chat.retryLoad}
          onAsk={chat.sendMessage}
        />

        <div className="composer">
          <PromptBar
            ref={prompt}
            isReplying={chat.isReplying}
            canSubmit={!active?.needsTurns}
            onSend={chat.sendMessage}
            onStop={stop}
            models={models}
            model={selectedModel}
            onModelChange={selectModel}
          />
          <p className="composer__note">{note}</p>
        </div>
      </main>
    </div>
  );
}
