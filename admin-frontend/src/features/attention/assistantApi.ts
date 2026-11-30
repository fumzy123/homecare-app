import { ApiError, apiClient } from "@/shared/lib/api-client";

export const QUESTION_LIMIT = 4000;
export const ASSISTANT_TIMEOUT_MS = 150_000;
export type AssistantStage = "preparing" | "looking_up_visits" | "responding";
export type AssistantEvent =
  | { type: "status"; stage: AssistantStage }
  | { type: "delta"; text: string };

export async function sendAssistantQuestion(
  message: string,
  signal: AbortSignal,
  onEvent: (event: AssistantEvent) => void = () => {},
): Promise<string> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal.addEventListener("abort", abort, { once: true });
  if (signal.aborted) abort();
  let timedOut = false;
  const timeout = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, ASSISTANT_TIMEOUT_MS);
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  try {
    // The fetch adapter returns the body before it finishes. Keep the shared
    // client's bearer-token and 401 refresh handling.
    const { data, headers } = await apiClient.post<ReadableStream<Uint8Array>>(
      "/api/ai/chat", { message }, {
        signal: controller.signal, timeout: ASSISTANT_TIMEOUT_MS,
        adapter: "fetch", responseType: "stream",
        headers: { Accept: "text/event-stream" },
      },
    );
    if (!headers["content-type"]?.includes("text/event-stream") || !data?.getReader) {
      throw new ApiError("Invalid response", "AI_INVALID_RESPONSE");
    }
    reader = data.getReader();
    const decoder = new TextDecoder("utf-8", { fatal: true });
    let buffer = "", reply = "";
    while (true) {
      const { value, done } = await reader.read();
      signal.throwIfAborted();
      buffer += decoder.decode(value, { stream: !done });
      let boundary;
      while ((boundary = /\r?\n\r?\n/.exec(buffer))) {
        const frame = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        if (frame.length > 65536) throw new ApiError("Invalid frame", "AI_INVALID_RESPONSE");
        const payload = frame.split(/\r?\n/).filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).replace(/^ /, "")).join("\n");
        if (!payload) continue; // SSE heartbeat/comment.
        let event;
        try { event = JSON.parse(payload); }
        catch { throw new ApiError("Invalid event", "AI_INVALID_RESPONSE"); }
        if (event?.type === "error" && typeof event.code === "string") {
          throw new ApiError("Assistant failed", event.code);
        }
        if (event?.type === "done" && reply.trim()) return reply;
        if (event?.type === "delta" && typeof event.text === "string") {
          reply += event.text;
          if (reply.length > 32000) throw new ApiError("Oversized reply", "AI_INVALID_RESPONSE");
          onEvent({ type: "delta", text: event.text });
        } else if (event?.type === "status" &&
            ["preparing", "looking_up_visits", "responding"].includes(event.stage)) {
          onEvent({ type: "status", stage: event.stage });
        } else {
          throw new ApiError("Invalid event", "AI_INVALID_RESPONSE");
        }
      }
      if (buffer.length > 65536) throw new ApiError("Oversized frame", "AI_INVALID_RESPONSE");
      if (done) throw new ApiError("Reply interrupted", "AI_STREAM_INTERRUPTED");
    }
  } catch (error) {
    if (timedOut) throw new ApiError("Assistant timed out", "AI_TIMEOUT");
    if (error instanceof ApiError || signal.aborted) throw error;
    throw new ApiError("Connection interrupted", "ERR_NETWORK");
  } finally {
    clearTimeout(timeout);
    signal.removeEventListener("abort", abort);
    if (reader) {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
    controller.abort();
  }
}
