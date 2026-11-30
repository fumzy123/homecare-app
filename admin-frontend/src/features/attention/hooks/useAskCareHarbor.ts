import { useEffect, useRef, useState } from "react";
import { onlineManager, useMutation } from "@tanstack/react-query";
import { ApiError } from "@/shared/lib/api-client";
import { QUESTION_LIMIT, sendAssistantQuestion } from "../assistantApi";
import type { AssistantEvent, AssistantStage } from "../assistantApi";

export interface AssistantExchange {
  id: string;
  question: string;
  reply: string;
  incomplete?: boolean;
}

function errorMessage(error: unknown): string {
  const code = error instanceof ApiError ? error.code : undefined;
  if (code === "AI_TIMEOUT" || code === "ECONNABORTED" || code === "ETIMEDOUT")
    return "The assistant took too long to respond. Your question is still here; please try again.";
  if (code === "ERR_NETWORK")
    return "Could not reach Care Harbor. Check your connection and try again.";
  if (code === "AI_UNAVAILABLE" || code === "AI_MODEL_UNAVAILABLE")
    return "The assistant is unavailable right now. Your question is still here; please try again shortly.";
  if (code === "AI_VISITS_UNAVAILABLE")
    return "Scheduled visits could not be retrieved. Please try again.";
  if (code === "AI_STREAM_INTERRUPTED")
    return "The reply was interrupted. Your question is still here; please try again.";
  return "Could not get a reply. Your question is still here; please try again.";
}

// Layer 3 state, retained by the user-keyed shell even while the panel is closed.
export function useAskCareHarbor() {
  const [draft, setDraft] = useState("");
  const [exchanges, setExchanges] = useState<AssistantExchange[]>([]);
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null);
  const [pendingReply, setPendingReply] = useState("");
  const [stage, setStage] = useState<AssistantStage>("preparing");
  const [error, setError] = useState<string | null>(null);
  const activeRequest = useRef<AbortController | null>(null);
  const mutation = useMutation({
    mutationFn: ({
      message,
      signal,
      onEvent,
    }: {
      message: string;
      signal: AbortSignal;
      onEvent: (event: AssistantEvent) => void;
    }) => sendAssistantQuestion(message, signal, onEvent),
    retry: false,
    networkMode: "always",
    gcTime: 0,
  });
  useEffect(
    () => () => {
      activeRequest.current?.abort();
      activeRequest.current = null;
    },
    [],
  );

  async function send() {
    if (activeRequest.current) return;
    const message = draft.trim();
    if (!message) return;
    if (message.length > QUESTION_LIMIT) {
      setError(
        `Keep your question to ${QUESTION_LIMIT.toLocaleString()} characters or fewer.`,
      );
      return;
    }
    if (!onlineManager.isOnline() || !navigator.onLine) {
      setError("You’re offline. Reconnect, then send your question again.");
      return;
    }
    const controller = new AbortController();
    activeRequest.current = controller;
    setError(null);
    setPendingQuestion(message);
    setPendingReply("");
    setStage("preparing");
    setDraft("");
    let partialReply = "";
    try {
      const reply = await mutation.mutateAsync({
        message,
        signal: controller.signal,
        onEvent: (event) => {
          if (activeRequest.current !== controller) return;
          if (event.type === "status") setStage(event.stage);
          else {
            partialReply += event.text;
            setPendingReply(partialReply);
          }
        },
      });
      if (activeRequest.current !== controller) return;
      setExchanges((current) => [
        ...current,
        { id: crypto.randomUUID(), question: message, reply },
      ]);
    } catch (cause) {
      if (activeRequest.current === controller) {
        if (partialReply.trim()) {
          setExchanges((current) => [...current, {
            id: crypto.randomUUID(), question: message, reply: partialReply, incomplete: true,
          }]);
        }
        setDraft(draft);
        setError(errorMessage(cause));
      }
    } finally {
      if (activeRequest.current === controller) {
        activeRequest.current = null;
        setPendingQuestion(null);
        setPendingReply("");
      }
    }
  }

  return {
    draft,
    setDraft,
    exchanges,
    pendingQuestion,
    pendingReply,
    stage,
    error,
    isPending: pendingQuestion !== null,
    send,
  };
}
