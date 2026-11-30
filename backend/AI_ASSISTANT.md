# Ask Care Harbor: local model connection

Application orchestration and prompts live in `app/services/ai/`. The request
factory in `app/api/deps.py` assembles **20 read-only tools**, their handlers,
a ToolRegistry and a ToolDispatcher. Contracts remain in `interfaces/ai/`,
validated inputs in `schemas/ai/`, and Ollama HTTP in `infrastructure/ai/`.
See [AI_TOOLS.md](AI_TOOLS.md) for the complete catalog, service mapping, result
limits and test coverage.

`POST /api/ai/chat` uses the existing admin guard and a trimmed 1–4,000 character
message. JSON clients receive `{ "reply": "..." }`. Clients sending
`Accept: text/event-stream` receive `status`, `delta`, `done` and safe `error`
events. Both paths advertise `ToolRegistry.model_tools()` and execute through
the same dispatcher. The existing `looking_up_visits` stage means an agency-record
lookup for any tool. No schema migration or conversation persistence is added.

`search_workers` now lists/counts workers with optional name and employment-status
filters. It uses OrgMemberService → EmploymentRepository.search, joining names to
non-deleted employment records in the authorized agency and fixing the worker role.
Every search word partially matches first or last name, ignoring case; SQL wildcard
characters are literal. Results omit contacts/pay and include exact total_count,
returned_count, offset and truncated. The default page is 10, maximum 100.

`search_shifts` replaces the advertised `get_scheduled_visits` tool. It delegates
through VisitQueryService to the existing ShiftService calendar query. Worker/client
UUIDs are optional filters combined with trusted agency scope. Scheduled is the
default occurrence status; callers can explicitly request other statuses. Inclusive
agency-local windows remain limited to 31 days, with recurring, moved and overnight
visits retained. `aggregate_shifts` computes counts and scheduled durations over all
matches; completed durations are not clocked attendance. Note presence and explicit
note content are separate tools. Scope IDs and permissions never come from the model.

Within assistant chat, organization lookup and the selected tool's reads run
sequentially in worker threads; model HTTP remains asynchronous. The request session
stays alive until an active read finishes, even after cancellation or a deadline.
Therefore a model deadline cannot interrupt an already-running synchronous SQL query.
Result pagination bounds model context, not all database work.

Each request permits one tool call and two model turns. Streaming keeps the first
planning turn private (including any provisional answer), then streams a final
text-only turn using Ollama's NDJSON protocol. Even no-lookup streaming requests
use two model turns; initial model loading/planning latency remains. Status events
report preparation, an actual record lookup, and answer generation. The adapter
ignores thinking fields, rejects tool calls in the final turn, preserves text
whitespace, and requires provider completion. Missing completion is an error.
For Gemma 4's final turn after a tool result, the provider enables thinking to
avoid empty answers reproduced with `think: false` on Ollama 0.40.16
([upstream issue](https://github.com/ollama/ollama/issues/18861)). Reasoning stays
private; only answer content is returned. This may increase generation time/tokens,
but the existing deadline, 512-token generation cap and two-turn limit still apply.
Planning and other models retain thinking disabled. Recheck this workaround after
an Ollama upgrade before removing it.
Unknown tools, extra
arguments (including agency IDs), invalid dates and repeated calls fail closed.
The tools cannot write records. Failed reads return an error, never an empty list.
As with any generated summary, model wording is not a deterministic report;
the corresponding application records remain the source of truth.

The local streaming smoke check found `gemma4:e4b`. The default is `gemma4:e4b`.
Run `ollama list` to confirm installation and ensure Ollama is running.
Backend settings (environment or `.env.local`):

```
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=gemma4:e4b
OLLAMA_TIMEOUT_SECONDS=120
```

For a Docker Desktop backend calling Ollama on the host, use
`http://host.docker.internal:11434`. Hosted backends need their own reachable
provider; localhost refers to the backend machine. Keep Ollama private.

Model calls share an overall deadline and have HTTP timeouts, no automatic retry, and a
512-token generation limit. Failures use the existing AppError envelope:
AI_TIMEOUT (504), AI_UNAVAILABLE / AI_MODEL_UNAVAILABLE (503), and
AI_PROVIDER_ERROR / AI_INVALID_RESPONSE (502). Provider response bodies are
not included in errors. Tool validation/loop errors use AI_INVALID_TOOL_CALL /
AI_TOOL_LIMIT (502); application read failures retain their service AppError codes; failed member
searches use MEMBER_SEARCH_UNAVAILABLE (503).
Thinking output and tool calls are not returned to the API caller.
For SSE, errors after HTTP headers are sent become terminal error events with a
safe code; they cannot change the already-sent HTTP status. An explicit done event
is required for success. Disconnect cleanup closes upstream iterators before the
request session is released. Responses use Cache-Control: no-store and
X-Accel-Buffering: no; verify hosted proxy buffering separately before rollout.
The chat POST remains a read-only billing exception; administrative
authentication still applies. Future tools must remain read-only to retain it.

Run `python -m pytest tests/services/ai tests/infrastructure/ai tests/services/test_calendar_window.py tests/services/test_billing_access.py tests/services/test_org_member_search.py tests/repositories/test_employment_repository.py`.
Provider/route tests mock external I/O; the visits integration test uses a real
isolated SQLite database with two agencies and checks that only SELECTs execute.
Assistant tests also block database reads deliberately to verify event-loop
responsiveness, asynchronous model calls, and session cleanup after cancellation
or timeout (including a failed read).
In the restricted Windows runner,
event-loop socket creation can hang; run the tests with local sockets allowed.
Real-model smoke testing should use fictional messages only.

The local streaming greeting smoke check used real Ollama and mocked agency I/O:
15 text fragments, first text at 30.45 seconds, completion at 30.68 seconds. This
confirms incremental delivery, not a latency benchmark or live-agency acceptance.
