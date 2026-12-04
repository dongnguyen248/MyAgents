# Feature Specification: Live Map and Command Log

**Feature Branch**: `commandlogimprove`

**Created**: 2026-12-03

**Status**: Draft - blocked on owner decisions in `plan.md`

**Input**: Upgrade Live Map and Command Log in three sequential increments:
action events, truthful test progress, and a responsive operator view.

## User Scenarios & Testing

### User Story 1 - Observe agent actions safely (Priority: P1)

As an operator, I need to see what each agent is reading, changing, running,
testing, or thinking about, so I can follow an active run without seeing content
or credentials.

**Independent Test**: Exercise reads, tree listings, file creates/modifies/deletes,
commands, and model calls; inspect the emitted start/end events and inject
telemetry failures without changing the wrapped operation's outcome.

**Acceptance Scenarios**:

1. **Given** a run reads or changes a file, **when** it executes, **then** the
   event identifies the action and sanitized target, with only numerical change
   counts where safely available.
2. **Given** a command or test runs, **when** it executes, **then** its action,
   batch position, status, and duration are visible without arguments or output.
3. **Given** older event data, **when** it is read, **then** optional new fields
   may be absent and existing consumers continue to work.
4. **Given** telemetry raises or fails to parse, **when** an operation runs,
   **then** its result, exception, timeout behavior, and control flow are unchanged.

### User Story 2 - See truthful test progress (Priority: P1)

As an operator, I need to see actual test progress and result counts while a
test is running, so I can distinguish meaningful progress from a stalled run.

**Independent Test**: Replay representative passing, failing, skipped, quiet,
verbose, and interrupted test output; verify bounded update rates, monotonic
reported progress, and absence of output text in map events.

**Acceptance Scenarios**:

1. **Given** a known percentage or test total, **when** it changes, **then** the
   log shows the measured progress and available counts.
2. **Given** no known percentage, **when** tests run, **then** progress is
   indeterminate rather than invented.
3. **Given** a test process times out or is killed, **when** it ends, **then**
   the last observed progress remains visible without inventing completion.
4. **Given** progress updates for an open span, **when** displayed, **then**
   they update that entry without adding fake commands or counter increments.

### User Story 3 - Navigate the live command log (Priority: P1)

As an operator, I need a responsive log below the map, so I can follow current
work, filter recent events, inspect failures, and copy safe metadata.

**Independent Test**: Drive a simulated read, edit, failing test, fix, and
passing test; exercise filters, selection, scrolling, copy, accessibility,
reconnection, and legacy events.

**Acceptance Scenarios**:

1. **Given** running work, **when** the log is rendered, **then** Now shows up
   to three active actions plus the remaining count; rows show time, action,
   safe target, available metrics, status, duration, and agent.
2. **Given** filters or a selected row, **when** the operator changes them,
   **then** agent/action/error filters and Detail selection remain synchronized.
3. **Given** a user scrolls away or hovers, **when** entries arrive, **then**
   automatic scrolling pauses and Jump to latest is available.
4. **Given** a run without commands, **when** the log is rendered, **then**
   the empty message appears once.
5. **Given** a narrow viewport, keyboard navigation, or reduced-motion
   preference, **when** the log and map are used, **then** they remain legible
   and operable without relying on color alone.

### Edge Cases

- Concurrent agents, grouped repeated actions, run switches, and older events
  without the new fields must not cause misleading selection or grouping.
- Snapshot/stream overlap, reconnects, and out-of-order arrival must not
  duplicate entries or misorder events.
- Progress, counts, and duration must not claim precision unsupported by
  available data.
- Malformed output, failed labels, slow telemetry, skipped commands, and
  failures partway through a multi-file change must not alter execution.
- Logs are bounded to 500 displayed rows, retaining recent errors; accessibility
  announcements and test progress updates are rate-limited.

## Requirements

### Functional Requirements

- **FR-001**: Record optional actions for reading, listing, creating, modifying,
  deleting, running, testing, thinking, fetching, gating, and committing.
- **FR-002**: Record only allowed metadata: sanitized names and numeric line
  counts, progress, test counts, durations, tokens, and batch positions.
  Never transfer file contents, diff text, command arguments or output, full
  URLs, model prompts/responses, or `TEST_PROGRESS` output tails into map events.
- **FR-003**: Apply per-file actions in actual order with truthful success or
  failure; do not report unexecuted changes as successful.
- **FR-004**: Classify supported test commands without exposing their arguments;
  preserve optional field compatibility across Python, JSON schema, TypeScript,
  and mocks.
- **FR-005**: Extract numeric test progress from runner output, use no more than
  two progress events per second when values change, and preserve the existing
  heartbeat independently.
- **FR-006**: Update the existing span for progress moments without inflating
  station, agent, or error totals. Metadata updates after an end may update only
  non-null numeric fields, never status, duration, or row order; updates for
  absent spans are discarded. Independent moment errors continue to use the
  existing rejected-pulse counting rules. Duplicate event ids are idempotent;
  numeric updates apply only when their timestamps are not older. Only moments
  with `metadataUpdate=true` are span metadata updates; missing, null, or false
  means an independent moment. `metadataUpdate=true` is invalid on any other
  phase.
- **FR-007**: Provide a distinct Command log card below the map with pinned
  current actions, repeated-action grouping, filters, Detail selection, safe
  copying, controlled auto-scroll, and one empty state.
- **FR-008**: Render bounded, windowed history; batch stream updates and dedupe
  snapshot/reconnect events by id while ordering by timestamp.
- **FR-009**: Show actual or indeterminate test progress, elapsed/timeout where
  available, action-aware map hubs, and status text/icons in addition to color.
- **FR-010**: Retain the 12-particle cap and honor reduced-motion preferences.
- **FR-011**: Require no new dependencies and preserve existing run and API
  behavior; perform security, contract, failure, accessibility, and regression
  testing for each increment.
- **FR-012**: Deliver 014a, 014b, and 014c sequentially; do not start a later
  increment until the preceding increment's required gates pass. Do not push or
  merge without explicit owner instruction.

### Key Entities

- **Action event**: A run-scoped event with identity, timestamp, span, action,
  sanitized target, status, optional numerical metrics, and attribution.
- **Command span**: The start, optional progress updates, and outcome of one
  operation; multiple spans may run concurrently across agents.
- **Command log**: A bounded, filterable, selectable representation of spans.

## Success Criteria

### Measurable Outcomes

- **SC-001**: In a real enabled run, reading, editing, running, and testing
  actions appear in execution order within one second of occurrence.
- **SC-002**: Representative pytest runs show measured increasing percentages
  and available pass/fail/skip counts, with no fabricated completion on timeout.
- **SC-003**: Synthetic secrets placed in arguments, paths, URLs, and output
  are absent from snapshots, event streams, the UI, and copied log text.
- **SC-004**: Legacy events remain usable; per-run display history is bounded
  to 500 rows and animated particles to 12.
- **SC-005**: Relevant backend and dashboard gates pass for each increment;
  results, decisions, risks, and any unverified checks are reported truthfully.

## Assumptions

- Operators use the existing Live Map access model; this feature adds no new
  authorization mechanism or external dependency.
- The prior, uncommitted CommandLog implementation is the starting point for
  014c and must not be duplicated or discarded.
- Observer callbacks are optional, accept metadata rather than file content or
  command output, and cannot change operation outcomes or exceptions.
- Test progress parsing and display contain only numbers, never test names.
- Operator-configured additions are read once at backend startup from
  `ASF_MAP_EXTRA_COMMANDS`, `ASF_MAP_EXTRA_EXTENSIONS`, `ASF_MAP_EXTRA_HOSTS`,
  and `ASF_MAP_EXTRA_FILES`, as comma-separated exact labels; restarting the
  backend is required after changes. Invalid entries are discarded, and the
  fixed defaults and mandatory validation cannot be disabled.
- Dashboard unit tests use the existing `node:test` runner without adding
  dependencies; interface checks use the mock scenario and manual inspection.

## Out of Scope / Future

- Displaying failing test node identifiers is a separate feature requiring a
  new owner decision and fail-closed redaction.
- Process isolation for stalled taps is deferred because the hub currently runs
  in-process and isolation requires an architectural redesign.

## Known Limitations

- A permanently stalled daemon worker can retain one immutable metadata-only
  event until its tap returns or the backend exits; a stalled diff worker can
  retain at most one bounded in-memory preimage/content pair until calculation
  returns. The number of retained items is bounded by the fixed worker limit;
  run, request, and workspace objects are released.
- Older clients show an unknown synthetic completion as `blocked`; newer clients
  use the optional `outcomeUnknown` marker to distinguish it.
