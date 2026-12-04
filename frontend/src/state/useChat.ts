import { useCallback, useEffect, useMemo, useReducer, useRef } from "react";
import { RequestAbortedError, type ChatClient } from "../api/chatClient";
import { ApiError, customerMessage, UnauthorizedError } from "../api/http";
import { buildAgentContext } from "../lib/context";
import { newConversationId, newMessageId, newTurnId } from "../lib/ids";
import type { Conversation, ConversationId, Customer, Turn, TurnId } from "../types";
import { activeConversation, chatReducer, emptyState, sortedConversations } from "./chatReducer";

const now = () => new Date().toISOString();

/**
 * All chat state and behaviour for the UI. Components get plain data and intent-named callbacks;
 * they never see the reducer or the client.
 *
 * The backend is the source of truth: the conversation list loads on mount, a conversation's turns
 * load the first time it is opened, and every send, stop and delete goes through the client.
 */
export function useChat(client: ChatClient, customer: Customer, model?: string) {
  const [state, dispatch] = useReducer(chatReducer, emptyState);

  /** The picker's current model. Read at send time, so a retry uses the current choice too. */
  const modelRef = useRef(model);
  modelRef.current = model;

  // Latest state for async callbacks, without re-creating them on every change.
  const stateRef = useRef(state);
  stateRef.current = state;

  /** One in-flight request per turn, so Stop and delete can cancel the right one. */
  const inflight = useRef(new Map<TurnId, AbortController>());
  /** Conversations whose turns are being fetched, so a second click doesn't fetch twice. */
  const hydrating = useRef(new Set<ConversationId>());

  const loadConversations = useCallback(async () => {
    dispatch({ type: "conversations/loading" });
    try {
      dispatch({ type: "conversations/load", summaries: await client.listConversations() });
    } catch (err) {
      if (!(err instanceof UnauthorizedError)) dispatch({ type: "conversations/failed" });
    }
  }, [client]);

  useEffect(() => {
    void loadConversations();
  }, [loadConversations]);

  useEffect(() => {
    const controllers = inflight.current;
    return () => controllers.forEach((c) => c.abort());
  }, []);

  const hydrate = useCallback(
    async (conversationId: ConversationId) => {
      if (hydrating.current.has(conversationId)) return;
      hydrating.current.add(conversationId);
      try {
        dispatch({ type: "conversation/hydrate", conversationId, turns: await client.loadTurns(conversationId) });
      } catch (err) {
        if (!(err instanceof UnauthorizedError)) {
          dispatch({ type: "conversation/hydrateFailed", conversationId, error: customerMessage(err) });
        }
      } finally {
        hydrating.current.delete(conversationId);
      }
    },
    [client],
  );

  // Opening a conversation that is only a summary fetches its turns.
  const active = activeConversation(state);
  useEffect(() => {
    if (active?.needsTurns && !active.loadError) void hydrate(active.conversationId);
  }, [active?.conversationId, active?.needsTurns, active?.loadError, hydrate]);

  /** Ask the agent for the AI side of `turn`, with every earlier completed turn as context. */
  const requestReply = useCallback(
    async (conversation: Conversation, turn: Turn) => {
      const { conversationId } = conversation;
      const controller = new AbortController();
      inflight.current.set(turn.turnId, controller);
      try {
        // The first turn creates the conversation on the server (idempotent, so retries are safe).
        if (conversation.turns[0]?.turnId === turn.turnId) await client.createConversation(conversationId);
        const res = await client.sendMessage({
          customer,
          conversationId,
          humanMessageId: turn.human.messageId,
          message: turn.human.content,
          context: buildAgentContext(conversation, { beforeTurnId: turn.turnId }),
          model: modelRef.current,
          signal: controller.signal,
        });
        dispatch({
          type: "turn/resolve",
          conversationId,
          turnId: turn.turnId,
          content: res.reply,
          citations: res.citations,
          messageId: res.messageId,
          now: now(),
        });
      } catch (err) {
        if (err instanceof RequestAbortedError || controller.signal.aborted) return; // Stop already updated it.
        dispatch({ type: "turn/fail", conversationId, turnId: turn.turnId, error: customerMessage(err), now: now() });
      } finally {
        if (inflight.current.get(turn.turnId) === controller) inflight.current.delete(turn.turnId);
      }
    },
    [client, customer],
  );

  const sendMessage = useCallback(
    (text: string) => {
      const content = text.trim();
      if (!content) return;
      const current = activeConversation(stateRef.current);
      if (current?.needsTurns) return; // still loading: the new turn would land before its history
      if (current?.turns.some((t) => t.ai.status === "pending")) return; // one run per conversation

      const at = now();
      const turn: Turn = {
        turnId: newTurnId(),
        human: { messageId: newMessageId(), role: "human", content, createdAt: at, status: "complete" },
        ai: { messageId: newMessageId(), role: "ai", content: "", createdAt: at, status: "pending" },
      };
      const conversation: Conversation = current
        ? { ...current, turns: [...current.turns, turn] }
        : { conversationId: newConversationId(), title: "", createdAt: at, updatedAt: at, turns: [turn] };

      dispatch({ type: "turn/start", conversationId: conversation.conversationId, turn, now: at });
      void requestReply(conversation, turn);
    },
    [requestReply],
  );

  const stopReply = useCallback((conversationId: ConversationId, turnId: TurnId) => {
    inflight.current.get(turnId)?.abort(); // closing the stream cancels the run on the server
    inflight.current.delete(turnId);
    dispatch({ type: "turn/stop", conversationId, turnId, now: now() });
  }, []);

  const retryReply = useCallback(
    (conversationId: ConversationId, turnId: TurnId) => {
      const conversation = stateRef.current.conversations.find((c) => c.conversationId === conversationId);
      const turn = conversation?.turns.find((t) => t.turnId === turnId);
      if (!conversation || !turn) return;
      const aiMessageId = newMessageId();
      dispatch({ type: "turn/retry", conversationId, turnId, aiMessageId, now: now() });
      void requestReply(conversation, turn);
    },
    [requestReply],
  );

  const retryLoad = useCallback(
    (conversationId: ConversationId) => {
      const conversation = stateRef.current.conversations.find((c) => c.conversationId === conversationId);
      if (conversation?.needsTurns) void hydrate(conversationId);
    },
    [hydrate],
  );

  const selectConversation = useCallback(
    (conversationId: ConversationId | null) => dispatch({ type: "conversation/select", conversationId }),
    [],
  );

  const deleteConversation = useCallback(
    async (conversationId: ConversationId) => {
      const conversation = stateRef.current.conversations.find((c) => c.conversationId === conversationId);
      conversation?.turns.forEach((t) => {
        inflight.current.get(t.turnId)?.abort();
        inflight.current.delete(t.turnId);
      });
      dispatch({ type: "conversation/delete", conversationId });
      for (let attempt = 0; attempt < 4; attempt++) {
        try {
          await client.deleteConversation(conversationId);
          return;
        } catch (err) {
          if (err instanceof UnauthorizedError) return;
          // 404: it never reached the server (its first send failed), or it is already gone.
          if (err instanceof ApiError && err.status === 404) return;
          if (!(err instanceof ApiError && err.code === "SESSION_BUSY")) break;
          // Stopping the reply frees the conversation a moment later.
          await new Promise((r) => setTimeout(r, 500 * (attempt + 1)));
        }
      }
      void loadConversations(); // put it back: the delete did not go through
    },
    [client, loadConversations],
  );

  const conversations = useMemo(() => sortedConversations(state), [state]);

  return {
    conversations,
    activeConversation: active,
    listStatus: state.listStatus,
    isReplying: Boolean(active?.turns.some((t) => t.ai.status === "pending")),
    sendMessage,
    stopReply,
    retryReply,
    retryLoad,
    reloadConversations: loadConversations,
    selectConversation,
    deleteConversation,
  };
}
