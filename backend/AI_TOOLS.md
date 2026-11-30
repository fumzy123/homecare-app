# Ask Care Harbor: read-only tool catalog

Phase 2 catalog, November 26, 2026. The request factory registers **20 tools**.
This adds 18 capabilities and expands the original two. `search_shifts` replaces
the model-facing `get_scheduled_visits`; the old helper remains for compatibility
tests and is not advertised alongside it.

## Capabilities and application services

| Tool | Capability | Application service |
| --- | --- | --- |
| `search_workers` | Optional name/status filters, worker list and exact matching count | OrgMemberService |
| `get_worker_details` | Identity and operational employment details | OrgMemberService |
| `search_clients` | Optional name/status filters, client list and exact matching count | ClientService |
| `get_client_details` | Client identity and status | ClientService |
| `search_shifts` | Date, worker, client and occurrence-status filters; exact count and page | VisitQueryService → ShiftService |
| `aggregate_shifts` | Full matching count and duration, optionally grouped by worker/client/status | VisitQueryService → ShiftService |
| `search_assignments` | Worker/client assignment periods and history | AssignmentService |
| `get_client_care_need` | Care revisions, activation boundaries and weekly slots | WeeklyCareNeedService |
| `search_coverage_gaps` | Outstanding coverage in latest care revisions | WeeklyCareNeedService |
| `get_worker_availability` | Recorded recurring weekly availability | WorkerAvailabilityService |
| `find_available_workers` | Candidate availability, leave, conflicts and hours checks | WorkerAvailabilityService → SchedulingChecker / ShiftService |
| `search_leave` | Recorded leave overlapping a date range | LeaveService |
| `search_worker_documents` | Missing, expired, expiring or unverified credential metadata | CredentialService |
| `search_care_requests` | Posted requests, status and coverage/interest counts | PlacementService |
| `get_care_request_details` | One request's slots and interested workers | PlacementService |
| `search_visit_documentation` | Visits with submitted or missing progress notes | VisitQueryService |
| `get_visit_note` | Authorized note text for one original occurrence | ProgressNoteService |
| `search_activity` | Recorded agency events with cursor pagination | ActivityService |
| `get_agency_attention` | Current Action Tower attention items | AttentionService |
| `get_billing_summary` | Stored plan, trial, access and last finalized usage | BillingService |

## Where the code lives

- `app/schemas/ai/catalog.py`: validated inputs for the expanded tools. Existing
  worker arguments and shared visit date validation remain in `schemas/ai/tools.py`.
- `app/services/ai/tools/handlers/`: small adapters grouped by directory,
  scheduling, care and operational capabilities; no SQL or transaction ownership.
- `app/services/ai/tools/catalog.py`: tool names, descriptions, schemas and handlers.
  The generic registry and dispatcher remain independent of these capabilities.
- `app/api/deps.py`: creates handlers from authorized services, registers the catalog,
  and injects the same registry into advertising and execution.
- `app/services/visit_query_service.py`: reusable calendar reporting and note-presence
  queries. Recurrence and scheduling rules still belong to ShiftService/domain code.
- Existing services/repositories gained focused read methods where needed.

## Result rules and limits

Every tool uses backend identity and agency scope. Model inputs cannot override
organization or role. Detail lookups reject foreign IDs; filtered queries cannot
expand beyond the authorized agency. No schema migration, external message, billing
refresh, read marker or other write is performed by these tools.

Worker/client pages default to 10 and allow up to 100 records. Other lists have
explicit bounds. `total_count` describes all matching records; `returned_count`
describes this page; `truncated` means more results follow. An offset page is not
a complete list, even when it is the last page. Activity uses `next_cursor`.

Visit windows remain limited to 31 inclusive agency-local days. Reports reuse
calendar-window projection for moved, recurring and overnight visits. Counts include
occurrences overlapping the window; durations are clipped to it. Status defaults
to scheduled except documentation, which defaults to completed. Aggregation includes
all matches regardless of list pagination. Its first 100 groups are bounded with
group count/truncation metadata. Completed-status duration is provisional delivered
care, **not clocked working hours or payroll evidence**.

All stored shifts require a worker. Uncovered recurring care is found through
coverage gaps; dropped visits are found with `search_shifts(statuses=['dropped'])`.
Coverage gaps describe the latest proposed care revisions, not historical gaps or
arbitrary future windows. Care revision results return up to 10 revisions; a specific
older version can be requested. Profile details intentionally omit contacts,
addresses, pay and clinical instructions.

Availability evaluates one same-day local interval and a bounded page of candidates.
`total_workers` is the candidate count, **not** the count found eligible. This checks
existing scheduling rules, not clinical suitability, travel time or a reservation.
Missing documents require an explicit document type; the result does not invent
which credentials are legally required. Only the explicit note-content tool exposes
note text (up to 20 entries / 6,000 characters); text is treated as untrusted data.
Billing returns stored status and last finalized usage, not a live payment check or
current-period estimate.

Result caps bound model input, not every underlying database operation. Calendar
projection and some existing service list methods still read all matches before
pagination. Measure larger-agency latency before expanding those limits.

## Validation and remaining work

`tests/services/ai/test_read_only_catalog.py` checks all 20 definitions, execution,
input validation, trusted scope and safe projections. `test_catalog_database.py`
uses real services/repositories with fictional SQLite records, blocks SQL writes,
checks two-agency isolation, credential/leave/coverage/availability behavior, and
verifies 105 visits are counted despite a 100-record page. Existing JSON/SSE route,
provider, recurrence, cancellation and one-call-budget tests remain in place.

Batch verification passed: 370 scoped backend tests, 21 chat component tests,
scoped Ruff/ESLint checks and the frontend production build. The build reports
its existing large-bundle warning; this batch does not change bundling.

The local Ollama endpoint was unreachable during this batch's smoke check. Live
selection accuracy with the expanded catalog and hosted PostgreSQL acceptance remain
pending; passing deterministic tests does not establish model accuracy.

The assistant still executes **one tool per request** and receives no previous
messages. Finding James's ID and then retrieving his visits in the same question
requires Phase 3's bounded multi-tool loop. Persistent follow-ups remain Phase 4.
`search_agency_documents` stays deferred to optional Phase 6.
