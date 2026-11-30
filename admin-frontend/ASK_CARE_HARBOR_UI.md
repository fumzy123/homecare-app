# Ask Care Harbor UI

The Action Tower includes **Your Work**, **Recent Activity**, and **Ask Care Harbor**.
The dashboard retains its embedded attention list; other pages retain the floating
launcher. Selecting Ask opens a full-height right column, 400–480 px wide, at desktop
widths of 1200 px and above. The page resizes and the left navigation remains intact.
Below 1200 px the assistant stacks above the page without covering it. Its questions
scroll independently of the composer. Returning to Work or Activity in the expanded
tower restores the floating panel; closing restores the page width.

The composer sends `{ message }` to the existing authenticated `POST /api/ai/chat`
with `Accept: text/event-stream`. Axios's fetch adapter reads the response body
incrementally, preserving the shared bearer-token and 401 refresh handling.
The UI appends text deltas to one reply, preserving newlines and escaping HTML.
Status messages distinguish preparation, record lookup and answer generation.
The existing `looking_up_visits` API stage displays "Looking up agency records…"
for all tools. The placeholder and introduction cover agency records, including
workers, clients, visits, coverage and totals; suggestions retain visits and worker search. Send or Enter submits; Shift+Enter adds a newline. Questions are trimmed and
limited to 4,000 characters. The request has a 150-second client timeout, allowing
for the backend's default 120-second model deadline. Other API timeouts are unchanged.

Each question is independent: the backend receives only the current question, not
the displayed transcript. Drafts and replies live in the user-keyed provider's memory,
survive tab changes, closing and route navigation, and clear on reload or user change.
Route navigation closes the panel, consistent with the existing tower. Closing or
changing tabs does not cancel a pending question; a user change/unmount aborts it and
ignores late results. Model errors retain the question for an explicit retry.
Partial replies are retained as explicitly incomplete after an error or premature
disconnect; only a done event establishes success. UTF-8 characters and SSE frames
may cross network chunks. The parser buffers incomplete frames, validates event
shapes and bounds answer/frame sizes. It follows new text only while the reader is
near the bottom. The composer remains read-only while a request is pending.
Pending requests block repeat submission; offline requests are never queued for reconnect.
There is no automatic model retry (the existing auth client may refresh a rejected JWT).

`AttentionProvider` remains the Layer 3 state owner. `ActionTowerTabs` and
`AskCareHarbor` are controlled Layer 2 components. The named `useAskCareHarbor` hook
owns the mutation, cancellation, draft, request status and transcript. Existing
attention/activity hooks and destinations are reused. Tabs support arrow keys,
Home/End, selected state and
panel relationships; Escape/minimize restores focus. Existing dialogs and mobile
navigation take precedence. Dashboard container queries respond to the space left
beside the assistant, rather than the browser width alone.

## Changed files

- `src/features/attention/components/ActionTowerTabs.tsx`: shared accessible tabs.
- `src/features/attention/components/AskCareHarbor.tsx`: suggestions, composer, replies and status.
- `src/features/attention/assistantApi.ts`: authenticated API request and response validation.
- `src/features/attention/hooks/useAskCareHarbor.ts`: chat state, mutation and recovery.
- `src/features/attention/components/AttentionProvider.tsx`: dock, state and focus handling.
- `src/features/attention/components/AttentionList.tsx`: shared tabs and controlled view.
- `src/features/attention/components/DashboardAttention.tsx`: embedded entry point.
- `src/features/attention/hooks/useAttention.ts`: shared tower selection callback.
- `src/features/attention/tower.css`: brand styling, dock and responsive layout.
- `src/features/dashboard/components/DashboardStatsStrip.tsx`: responsive grid hook.
- `src/routes/_protected.tsx`: page content sizing container.
- `src/routes/_protected/dashboard/index.tsx`: responsive dashboard grid hook.
- `tests/ask-care-harbor.browser.cjs`: real-route browser regression suite.
- `tests/ask-care-harbor.test.jsx`: component/hook/API contract and lifecycle checks.

## Verification

Streaming update (November 16, 2026): the production build, scoped lint and 21
frontend tests passed. The Edge browser suite now uses a local HTTP SSE fixture
that holds the response open after its first sentence: the first text is visible
before the second sentence is released, and completion produces one reply. It
also checks plain-text safety, responsive layouts and the existing recovery paths.
Backend streaming regressions include isolated real SQLite agency queries and
provider/disconnect cleanup. See `../backend/AI_ASSISTANT.md` for the real Ollama
smoke result. Hosted buffering and live-agency acceptance remain separate checks.

On November 10, 2026: production build, scoped ESLint and 14 component tests passed.
The Edge browser suite passed with fictional intercepted auth/API data at 320, 390,
768, 1024, 1200 and 1440 px. It covers resizing without overlap, unchanged navigation,
tabs/focus, drafts, work/activity, modal precedence, short screens, authenticated chat
payloads, loading/duplicate protection, replies, safe text rendering, explicit retry,
offline recovery, malformed responses and session reset. No agency-write endpoint is
called. Desktop and mobile screenshots were visually reviewed.

The 57 existing backend AI route/provider/tool tests passed. A separate smoke check
sent a fictional greeting through the actual FastAPI route, AssistantService and local
`gemma4:e4b` provider: HTTP 200, `Hello!`. Identity and organization I/O were mocked in
that check; no real agency records were used. This is not an authenticated live-agency
browser acceptance test. Vite still reports the large-bundle advisory.

For real use, run the backend configured by `VITE_BACKEND_API_URL` and its reachable
Ollama provider; see `../backend/AI_ASSISTANT.md`. The local model was reachable during
verification, but no API server was listening on `127.0.0.1:8000`. No backend code,
credentials, model settings, migrations or deployment configuration were changed.

To repeat, start Vite with dummy configuration (PowerShell, from `admin-frontend`):

```powershell
$env:VITE_SUPABASE_URL='http://127.0.0.1:5217'
$env:VITE_BACKEND_API_URL='http://127.0.0.1:5217'
$env:VITE_SUPABASE_PUBLISHABLE_KEY='test-public-key'
$env:VITE_STRIPE_PUBLISHABLE_KEY='pk_test_fixture'
node node_modules/vite/bin/vite.js --host 127.0.0.1 --port 5217
```

Run `npm run test:components -- tests/ask-care-harbor.test.jsx` for component checks.
In another terminal run `node tests/ask-care-harbor.browser.cjs` for browser checks. Set
`PLAYWRIGHT_MODULE` if Playwright is installed in a shared location. Optional:
`ASK_CARE_TEST_URL` (must match both dummy URLs), `ASK_CARE_SCREENSHOT_DIR`, and
`BROWSER_CHANNEL` (default `msedge`). These tests do not use real accounts or data.
