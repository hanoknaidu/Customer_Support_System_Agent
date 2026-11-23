import { useCallback, useEffect, useMemo, useReducer, useRef } from "react";
import { RequestAbortedError, type ChatClient } from "../api/chatClient";
import { seedState } from "../api/seed";
import { buildAgentContext } from "../lib/context";
import { newConversationId, newMessageId, newTurnId } from "../lib/ids";
import type { Conversation, ConversationId, Customer, Turn, TurnId } from "../types";
import { activeConversation, chatReducer, sortedConversations, type ChatState } from "./chatReducer";
import { loadState, saveState } from "./storage";

const now = () => new Date().toISOString();

function initState(): ChatState {
  return loadState() ?? seedState();
}

/**
 * All chat state and behaviour for the UI. Components get plain data and intent-named callbacks;
 * they never see the reducer, storage or the client.
 */
export function useChat(client: ChatClient, customer: Customer) {
  const [state, dispatch] = useReducer(chatReducer, undefined, initState);

  // Latest state for async callbacks, without re-creating them on every change.
  const stateRef = useRef(state);
  stateRef.current = state;

  /** One in-flight request per turn, so Stop and delete can cancel the right one. */
  const inflight = useRef(new Map<TurnId, AbortController>());

  useEffect(() => saveState(state), [state]);

  useEffect(() => {
    const controllers = inflight.current;
    return () => controllers.forEach((c) => c.abort());
  }, []);

  /** Ask the agent for the AI side of `turn`, with every earlier completed turn as context. */
  const requestReply = useCallback(
    async (conversation: Conversation, turn: Turn) => {
      const { conversationId } = conversation;
      const controller = new AbortController();
      inflight.current.set(turn.turnId, controller);
      try {
        const res = await client.sendMessage({
          customer,
          conversationId,
          humanMessageId: turn.human.messageId,
          message: turn.human.content,
          context: buildAgentContext(conversation, { beforeTurnId: turn.turnId }),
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
        if (err instanceof RequestAbortedError) return; // Stop already updated the turn.
        dispatch({
          type: "turn/fail",
          conversationId,
          turnId: turn.turnId,
          error: err instanceof Error ? err.message : "Something went wrong.",
          now: now(),
        });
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
      if (current?.turns.some((t) => t.ai.status === "pending")) return; // one run per session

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
    inflight.current.get(turnId)?.abort();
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

  const selectConversation = useCallback(
    (conversationId: ConversationId | null) => dispatch({ type: "conversation/select", conversationId }),
    [],
  );

  const deleteConversation = useCallback((conversationId: ConversationId) => {
    const conversation = stateRef.current.conversations.find((c) => c.conversationId === conversationId);
    conversation?.turns.forEach((t) => {
      inflight.current.get(t.turnId)?.abort();
      inflight.current.delete(t.turnId);
    });
    dispatch({ type: "conversation/delete", conversationId });
  }, []);

  const conversations = useMemo(() => sortedConversations(state), [state]);
  const active = activeConversation(state);

  return {
    conversations,
    activeConversation: active,
    isReplying: Boolean(active?.turns.some((t) => t.ai.status === "pending")),
    sendMessage,
    stopReply,
    retryReply,
    selectConversation,
    deleteConversation,
  };
}
