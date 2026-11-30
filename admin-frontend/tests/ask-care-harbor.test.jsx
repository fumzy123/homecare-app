import React, { act } from "react";
import { createRoot } from "react-dom/client";
import {
  QueryClient,
  QueryClientProvider,
  onlineManager,
} from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { AskCareHarbor } from "../src/features/attention/components/AskCareHarbor";
import { useAskCareHarbor } from "../src/features/attention/hooks/useAskCareHarbor";
import { ApiError } from "../src/shared/lib/api-client";
import { sendAssistantQuestion } from "../src/features/attention/assistantApi";

const post = vi.hoisted(() => vi.fn());
vi.mock("../src/shared/lib/api-client", () => ({
  apiClient: { post },
  ApiError: class extends Error {
    constructor(message, code) {
      super(message);
      this.code = code;
    }
  },
}));
const encode = (event) => new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`);
const response = (reply) => ({
  headers: { "content-type": "text/event-stream" },
  data: new ReadableStream({ start(controller) {
    controller.enqueue(encode({ type: "delta", text: reply }));
    controller.enqueue(encode({ type: "done" }));
    controller.close();
  }}),
});
let root, container, qc, chat;
function Harness() {
  chat = useAskCareHarbor();
  return (
    <AskCareHarbor
      {...chat}
      onDraftChange={chat.setDraft}
      onSend={() => void chat.send()}
    />
  );
}
const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 10));
  });
const draft = (value) => act(async () => chat.setDraft(value));
const send = async () => {
  await act(async () => {
    void chat.send();
  });
  await settle();
};
beforeEach(async () => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  post.mockReset();
  onlineManager.setOnline(true);
  qc = new QueryClient({ defaultOptions: { mutations: { retry: 3 } } });
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () =>
    root.render(
      <QueryClientProvider client={qc}>
        <Harness key="first-user" />
      </QueryClientProvider>,
    ),
  );
});
afterEach(async () => {
  await act(async () => {
    root.unmount();
    onlineManager.setOnline(true);
  });
  container.remove();
  qc.clear();
});

test("sends only the trimmed current question with the model deadline and safely displays a real reply", async () => {
  expect(container.querySelector("textarea").placeholder).toBe(
    "Ask about your agency’s records…",
  );
  post.mockImplementation(() => Promise.resolve(response("First line\n<img src=x onerror=alert(1)>")));
  await draft("  Tomorrow’s scheduled visits?  ");
  await send();
  expect(post).toHaveBeenCalledWith(
    "/api/ai/chat",
    { message: "Tomorrow’s scheduled visits?" },
    { signal: expect.any(AbortSignal), timeout: 150000, adapter: "fetch", responseType: "stream", headers: { Accept: "text/event-stream" } },
  );
  expect(chat.draft).toBe("");
  expect(container.querySelector('[role="log"]').textContent).toContain(
    "<img src=x onerror=alert(1)>",
  );
  expect(container.querySelector("img")).toBeNull();
  await draft("This week?");
  await send();
  expect(post.mock.calls[1][1]).toEqual({ message: "This week?" });
  expect(chat.exchanges).toHaveLength(2);
});

test("blocks blank/oversized questions and accepts the API limit", async () => {
  await draft("  \n ");
  await send();
  await draft("a".repeat(4001));
  await send();
  expect(post).not.toHaveBeenCalled();
  expect(chat.error).toContain("4,000");
  post.mockResolvedValue(response("Received."));
  await draft("a".repeat(4000));
  await send();
  expect(post).toHaveBeenCalledTimes(1);
});

test("pending state prevents same-tick duplicates and keeps the question visible", async () => {
  let finish;
  post.mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  await draft("Scheduled visits tomorrow?");
  await act(async () => {
    void chat.send();
    void chat.send();
  });
  await settle();
  expect(post).toHaveBeenCalledTimes(1);
  expect(container.querySelector("textarea").readOnly).toBe(true);
  expect(container.querySelector("textarea").value).toBe("");
  expect(container.querySelector('[role="log"]').textContent).toContain("Scheduled visits tomorrow?");
  expect(container.querySelector('[role="status"]').textContent).toContain(
    "preparing a reply",
  );
  expect(
    container.querySelector('[aria-label="Sending question"]').disabled,
  ).toBe(true);
  await act(async () => finish(response("A reply from the API.")));
  await settle();
  expect(chat.exchanges).toHaveLength(1);
  expect(container.querySelector("textarea").readOnly).toBe(false);
});

test.each([
  "AI_TIMEOUT",
  "AI_MODEL_UNAVAILABLE",
  "ERR_NETWORK",
  "AI_VISITS_UNAVAILABLE",
])("retains drafts after %s and retries only on request", async (code) => {
  post.mockRejectedValueOnce(
    new ApiError("Provider internal details must not be displayed", code),
  );
  await draft("Tomorrow?");
  await send();
  expect(chat.draft).toBe("Tomorrow?");
  expect(chat.exchanges).toHaveLength(0);
  expect(container.querySelector('[role="alert"]')).not.toBeNull();
  expect(container.textContent).not.toContain("Provider internal details");
  expect(post).toHaveBeenCalledTimes(1);
  post.mockResolvedValueOnce(response("Recovered."));
  await send();
  expect(post).toHaveBeenCalledTimes(2);
  expect(chat.exchanges).toHaveLength(1);
});

test.each([{}, { reply: "" }, { reply: "   " }, { reply: 123 }, null])(
  "rejects malformed response %j without an invented answer",
  async (data) => {
    post.mockResolvedValue(response(data?.reply));
    await draft("Tomorrow?");
    await send();
    expect(chat.error).toContain("Could not get a reply");
    expect(chat.draft).toBe("Tomorrow?");
    expect(chat.exchanges).toHaveLength(0);
  },
);

test("offline questions are never queued or sent automatically on reconnect", async () => {
  await act(async () => onlineManager.setOnline(false));
  await draft("Tomorrow?");
  await send();
  expect(chat.error).toContain("offline");
  expect(post).not.toHaveBeenCalled();
  await act(async () => onlineManager.setOnline(true));
  await settle();
  expect(post).not.toHaveBeenCalled();
  post.mockResolvedValue(response("Now connected."));
  await send();
  expect(post).toHaveBeenCalledTimes(1);
});

test("user change aborts the old request and cannot show its late reply in the new session", async () => {
  let finish;
  post.mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  await draft("Previous agency question");
  await send();
  const signal = post.mock.calls[0][2].signal;
  await act(async () =>
    root.render(
      <QueryClientProvider client={qc}>
        <Harness key="next-user" />
      </QueryClientProvider>,
    ),
  );
  expect(signal.aborted).toBe(true);
  await act(async () => finish(response("Previous agency reply")));
  await settle();
  expect(chat.draft).toBe("");
  expect(chat.exchanges).toEqual([]);
  expect(container.textContent).not.toContain("Previous agency");
});

test("renders incremental text before completion and preserves a failed partial answer", async () => {
  let stream;
  post.mockResolvedValue({ headers: { "content-type": "text/event-stream" },
    data: new ReadableStream({ start(controller) { stream = controller; } }) });
  await draft("Tomorrow?");
  await send();
  await act(async () => stream.enqueue(encode({ type: "status", stage: "looking_up_visits" })));
  expect(container.querySelector('[role="status"]').textContent).toBe("Looking up agency records…");
  await act(async () => stream.enqueue(encode({ type: "delta", text: "First part" })));
  expect(container.querySelector('[role="log"]').textContent).toContain("First part");
  expect(chat.isPending).toBe(true);
  expect(chat.exchanges).toHaveLength(0);
  await act(async () => stream.enqueue(encode({ type: "delta", text: " continues" })));
  expect(chat.pendingReply).toBe("First part continues");
  await act(async () => stream.enqueue(encode({ type: "error", code: "AI_TIMEOUT" })));
  await settle();
  expect(chat.isPending).toBe(false);
  expect(chat.exchanges[0]).toMatchObject({ reply: "First part continues", incomplete: true });
  expect(container.textContent).toContain("Incomplete reply");
  expect(chat.draft).toBe("Tomorrow?");
  expect(post).toHaveBeenCalledTimes(1);
});

test("decodes split UTF-8 and event boundaries and appends exactly once", async () => {
  const body = new TextEncoder().encode(': heartbeat\r\n\r\ndata: {"type":"delta","text":"Renée 🏠\\n"}\r\n\r\ndata: {"type":"delta","text":"Next"}\n\ndata: {"type":"done"}\n\n');
  post.mockResolvedValue({ headers: { "content-type": "text/event-stream" },
    data: new ReadableStream({ start(controller) {
      for (const byte of body) controller.enqueue(new Uint8Array([byte]));
      controller.close();
    } }) });
  const events = [];
  const reply = await sendAssistantQuestion("Hello", new AbortController().signal, (event) => events.push(event));
  expect(reply).toBe("Renée 🏠\nNext");
  expect(events).toHaveLength(2);
});

test.each([
  ['data: {"type":"delta","text":"partial"}\n\n', "AI_STREAM_INTERRUPTED"],
  ['data: not-json\n\n', "AI_INVALID_RESPONSE"],
  ['data: {"type":"done"}\n\n', "AI_INVALID_RESPONSE"],
  ['data: {"type":"thinking","text":"hidden"}\n\n', "AI_INVALID_RESPONSE"],
])("rejects broken stream %s", async (body, code) => {
  post.mockResolvedValue({ headers: { "content-type": "text/event-stream" },
    data: new ReadableStream({ start(controller) {
      controller.enqueue(new TextEncoder().encode(body)); controller.close();
    } }) });
  await expect(sendAssistantQuestion("Hello", new AbortController().signal)).rejects.toMatchObject({ code });
});

test("deadline covers a stalled response body and cancels its reader", async () => {
  vi.useFakeTimers();
  let cancelled = false;
  post.mockImplementation((url, body, config) => Promise.resolve({
    headers: { "content-type": "text/event-stream" },
    data: new ReadableStream({ start(controller) {
      config.signal.addEventListener("abort", () => {
        cancelled = true;
        controller.error(new DOMException("Aborted", "AbortError"));
      });
    } }),
  }));
  try {
    const request = sendAssistantQuestion("Hello", new AbortController().signal);
    const assertion = expect(request).rejects.toMatchObject({ code: "AI_TIMEOUT" });
    await vi.advanceTimersByTimeAsync(150000);
    await assertion;
    expect(cancelled).toBe(true);
  } finally { vi.useRealTimers(); }
});
