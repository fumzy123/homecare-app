import { useEffect, useId, useRef } from "react";
import {
  ArrowUp,
  ArrowUpRight,
  CalendarDays,
  CalendarRange,
  Search,
  Sparkles,
} from "lucide-react";
import { QUESTION_LIMIT } from "../assistantApi";
import type { AssistantExchange } from "../hooks/useAskCareHarbor";
import type { AssistantStage } from "../assistantApi";

const suggestions = [
  {
    icon: CalendarDays,
    label: "Plan the day",
    question: "What visits are scheduled for tomorrow?",
  },
  {
    icon: CalendarRange,
    label: "Look ahead",
    question: "What visits are scheduled for this week?",
  },
  {
    icon: Search,
    label: "Find a worker",
    question: "Find workers named Angela.",
  },
];

// Layer 2: controlled chat UI; requests and session state belong to the shell hook.
export function AskCareHarbor({
  draft,
  onDraftChange,
  exchanges,
  pendingQuestion,
  pendingReply,
  stage,
  error,
  isPending,
  onSend,
}: {
  draft: string;
  onDraftChange: (draft: string) => void;
  exchanges: AssistantExchange[];
  pendingQuestion: string | null;
  pendingReply: string;
  stage: AssistantStage;
  error: string | null;
  isPending: boolean;
  onSend: () => void;
}) {
  const id = useId();
  const composer = useRef<HTMLTextAreaElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const followReply = useRef(true);
  const wasPending = useRef(isPending);
  const hasConversation = exchanges.length > 0 || isPending;
  useEffect(() => {
    // Scroll only the transcript, so sending never moves the dashboard.
    if (isPending && !wasPending.current) followReply.current = true;
    if (scroll.current && followReply.current) scroll.current.scrollTop = scroll.current.scrollHeight;
  }, [exchanges.length, isPending, pendingReply]);
  useEffect(() => {
    // Do not steal focus if the admin has moved back to the page while waiting.
    if (
      wasPending.current &&
      !isPending &&
      document.activeElement?.closest(".ask-care-composer")
    )
      composer.current?.focus();
    wasPending.current = isPending;
  }, [isPending]);
  return (
    <div className="ask-care-harbor">
      <div className="ask-care-scroll" ref={scroll} onScroll={(event) => {
        const el = event.currentTarget;
        followReply.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
      }}>
        {!hasConversation ? (
          <>
            <div className="ask-care-mark" aria-hidden="true">
              <Sparkles size={25} strokeWidth={1.4} />
            </div>
            <p className="ask-care-eyebrow">A little clarity for your day</p>
            <h3>
              What’s on
              <br />
              your mind?
            </h3>
            <p className="ask-care-intro">
              Ask about workers, clients, visits, care coverage or agency totals. Include the
              relevant dates and names in each question.
            </p>
            <p className="ask-care-suggestion-label">Try a question</p>
            <div className="ask-care-suggestions">
              {suggestions.map(({ icon: Icon, label, question }) => (
                <button
                  key={question}
                  type="button"
                  onClick={() => {
                    onDraftChange(question);
                    composer.current?.focus();
                  }}
                >
                  <Icon size={18} strokeWidth={1.5} aria-hidden="true" />
                  <span>
                    <small>{label}</small>
                    <span>{question}</span>
                  </span>
                  <ArrowUpRight size={16} aria-hidden="true" />
                </button>
              ))}
            </div>
          </>
        ) : (
          <p className="ask-care-eyebrow ask-care-transcript-heading">
            Ask Care Harbor
          </p>
        )}
        <div
          role="log"
          aria-label="Questions and replies"
          aria-live="polite"
          aria-relevant="additions"
          aria-busy={isPending}
          className="ask-care-transcript"
        >
          {exchanges.map((exchange) => (
            <div key={exchange.id} className="ask-care-exchange">
              <div className="ask-care-message ask-care-question">
                <p className="ask-care-message-label">You</p>
                <p>{exchange.question}</p>
              </div>
              <div className="ask-care-message ask-care-reply">
                <p className="ask-care-message-label">Care Harbor</p>
                <p>{exchange.reply}</p>
                {exchange.incomplete && <p className="ask-care-message-label">Incomplete reply — please retry your question.</p>}
              </div>
            </div>
          ))}
          {pendingQuestion !== null && (
            <div className="ask-care-message ask-care-question">
              <p className="ask-care-message-label">You</p>
              <p>{pendingQuestion}</p>
            </div>
          )}
          {pendingReply && (
            <div className="ask-care-message ask-care-reply">
              <p className="ask-care-message-label">Care Harbor</p>
              <p>{pendingReply}</p>
            </div>
          )}
        </div>
        {isPending && (
          <p role="status" className="ask-care-pending">
            {/* The existing API stage covers all agency record lookups. */}
            {stage === "looking_up_visits" ? "Looking up agency records…"
              : stage === "responding" ? "Care Harbor is writing a reply…"
              : "Care Harbor is preparing a reply…"}
          </p>
        )}
      </div>
      <form
        className="ask-care-composer"
        onSubmit={(event) => {
          event.preventDefault();
          onSend();
        }}
      >
        {error && (
          <div role="alert" className="ask-care-error">
            <p>{error}</p>
          </div>
        )}
        <div className="ask-care-input-wrap">
          <label htmlFor={id} className="sr-only">
            Your question for Care Harbor
          </label>
          <textarea
            ref={composer}
            id={id}
            value={draft}
            readOnly={isPending}
            onChange={(event) => onDraftChange(event.target.value)}
            onKeyDown={(event) => {
              if (
                event.key === "Enter" &&
                !event.shiftKey &&
                !event.nativeEvent.isComposing
              ) {
                event.preventDefault();
                if (!isPending) onSend();
              }
            }}
            placeholder="Ask about your agency’s records…"
            rows={3}
            maxLength={QUESTION_LIMIT}
            aria-describedby={`${id}-help ${id}-keys`}
          />
          <div className="ask-care-composer-actions">
            <span id={`${id}-keys`} className="ask-care-key-hint">
              Enter to send · Shift + Enter for a new line
            </span>
            <button
              type="submit"
              disabled={
                isPending ||
                !draft.trim() ||
                draft.trim().length > QUESTION_LIMIT
              }
              aria-label={
                isPending
                  ? "Sending question"
                  : error
                    ? "Retry question"
                    : "Send question"
              }
            >
              <ArrowUp size={18} aria-hidden="true" />
            </button>
          </div>
        </div>
        <p id={`${id}-help`}>
          Each question is answered separately. Check replies against your
          agency records. This chat clears when you reload.
        </p>
      </form>
    </div>
  );
}
