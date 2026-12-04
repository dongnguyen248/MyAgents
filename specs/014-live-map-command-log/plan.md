# Implementation Plan: Live Map and Command Log

**Branch**: `commandlogimprove` | **Date**: 2026-12-03 | **Spec**: [spec.md](./spec.md)

**Status**: Draft - owner decisions recorded; implementation pending.

## Summary

Deliver three stacked, independently verified increments: 014a adds a
backward-compatible action contract and action spans; 014b adds measured test
progress; 014c extends the existing CommandLog and Live Map.

## Technical Context

- Backend: existing Python, Pydantic, FastAPI, sandbox ports, and pytest.
- Dashboard: existing React/TypeScript, Vite, and Node `node:test`; no new
  dependencies.
- Event store: bounded in-memory `MapHub`, snapshot and SSE routes.
- Performance: action visibility within one second; progress updates no more
  than twice per second; 500 log rows and 12 moving particles maximum.
- Privacy: sanitized names and numeric metadata only; no command arguments,
  output, file contents, diff text, full URLs, or model content.

## Constitution Check

- Use existing ports, sanitizers, secret redaction, and canonical constants.
- Preserve operation outcomes and backwards-compatible optional wire fields.
- Maintain code-structure limits and truthful verification; no new dependencies.
- Run the repository's Python, dashboard, structure, security, and secret gates
  as applicable, and execute pre-commit without bypassing hooks.
- Do not push, merge, or mark tasks `[x]` without the required owner instruction
  and commit hash.

## Project Structure

- Contract: `src/asf/contracts/map_events.py`,
  `contracts/schemas/map-event.schema.json`, `apps/dashboard/src/types/map.ts`.
- Action instrumentation: `src/asf/tools/map_wrap.py`,
  `src/asf/tools/changeset_apply.py`, `src/asf/tools/local.py`,
  `src/asf/models/map_tap.py`.
- Test progress: `src/asf/tools/local_process.py`, a pure parser under
  `src/asf/tools/`, `src/asf/api/service/map_hub.py`, and dashboard board logic.
- UI: existing `apps/dashboard/src/features/liveMap/components/CommandLog/`,
  `apps/dashboard/src/pages/LiveMap/`, and `apps/dashboard/src/components/livemap/`.
- Existing CommandLog is uncommitted in this worktree; preserve and extend it
  in 014c rather than creating a second component.

## Existing Integration Findings

- `MapRepository` emits read/list spans through `_Reporter`; `MapTapGateway`
  emits model spans.
- `MapSandbox.run_with_options` delegates directly when the inner sandbox
  supports options, bypassing its existing span emission. `run` starts only the
  first command before delegating the whole batch; later spans are reconstructed
  after completion, so this is not sufficient for real-time command starts.
- `apply_changeset` validates the complete set then applies file operations
  sequentially. There is no existing per-file observation hook. The direct and
  managed workspace paths both call it.
- `FileChange` carries full replacement content, not a diff or line counts.
  Calculating exact added/removed lines for modifications requires the previous
  content as well as a defined comparison method.
- Existing `path_label` keeps the last two components and `shell_label` keeps
  the executable name; neither alone proves that a secret embedded in those
  names is redacted. Treat this as a privacy risk, not as evidence of safety.
- The event contract has a final `durationMs` but no test timeout field.
  `TEST_PROGRESS` carries timeout and a redacted output tail; the tail must
  never enter a map event.
- `MapHub` counts every `moment` as a station/agent event, and `mapBoard`
  currently appends moments, so progress moments need explicit handling.

## Owner Decisions

- **D1 Resolved**: Add optional callbacks defaulting to `None`, supplied through
  the execution path. Preserve old and fake sandbox callers. Catch callback
  failures at the execution boundary. Callback inputs are raw metadata only:
  path, executable name, action, and numeric line counts, never file content
  or command output. Scan/redact all map labels using existing security helpers
  and fall back to generic labels if scanning fails or a label resembles a
  secret, including suspicious executable names. Test injected failures and
  synthetic secrets in paths and executables.
- **D2 Resolved**: For creates count new lines; for deletes
  count existing lines when safely readable; for modifications compare old and
  new lines with bounded `difflib` and autojunk. Cap at 256,000 bytes and 5,000
  lines, using named constants. Binary, oversized, unreadable, missing, or
  undecodable files yield `None` for unavailable counts. Read directly from the
  target workspace, not through the map repository. Never persist, emit, or log
  content or diff text. UI shows counts only when both values are present.
- **D3 Resolved**: Never emit or display failed test names or node identifiers.
  Parser results contain numbers only; test secret-like names across event,
  snapshot, stream, and UI boundaries.
- **D4 Resolved**: Define optional `timeoutSeconds` (integer, minimum 1,
  default `None`) in all contract representations in 014a; populate from the
  command's configured timeout in 014b. UI displays elapsed alone if absent.
- **D5 Resolved**: Use the existing `node:test` suite and package script. Place
  progress reduction, grouping, bounds, deduplication, filters, duration
  formatting, and safe copy formatting in pure dashboard library functions.
  Keep components thin; do not add DOM test dependencies or render tests.
  Validate the UI manually using the mock run and record how to inspect it.

- **D6 Resolved**: Capture the pre-change file once, synchronously, only for
  modify/delete, directly in the target workspace before writing or deleting.
  Stat first and skip files above 256,000 bytes. Per ChangeSet, cap preimage
  capture at 2 MB and 200 files; skipped, unreadable, binary, or undecodable
  files have unavailable counts. Use named constants for all limits. Compute
  diffs off the execution path in a bounded background queue; a full queue
  drops the calculation without blocking and leaves counts unavailable.
  Snapshots are memory-only and must not enter events, logs, exceptions, reprs,
  or callback arguments; release them after calculation. Each capture and
  observer failure must leave application outcome, exception, and order intact,
  with no significant timing impact. Test all boundary and failure cases.

- **D7 Resolved**: Move metadata-update handling into 014a. Update existing
  spans with non-null numeric fields, including after end without changing
  status, duration, order, or counters. Discard orphan metadata updates, retain
  independent moment/error behavior, deduplicate event ids, and use timestamps
  to prevent older updates overwriting newer values. Apply equivalent semantics
  to the backend snapshot and dashboard reducer, with regression tests.

- **D8 Resolved**: Add optional `metadataUpdate: bool | None`, default `None`,
  to the synchronized contract. Only `phase=moment` may carry `true`. A true
  value marks a metadata-only update for an existing span; if no span exists,
  discard it. Absent, null, and false values preserve independent legacy
  moments, including rejected pulses. Only diff and test-progress producers
  set the flag. Test legacy and orphan events, validation, counters, duplicate
  ids, and equivalent backend/frontend reconstruction.

- **D9 Resolved**: Use in-memory, exact-match trust sets. Derive file labels
  from the committed tree at the run ref, with a 20,000-file limit; derive host
  labels from configured hosting and model endpoints and the specified local
  hosts. The fixed command allowlist is `pytest`, `python`, `python3`, `py`,
  `pip`, `ruff`, `mypy`, `git`, `node`, `npm`, `npx`, `pnpm`, `yarn`, `tsc`,
  `eslint`, `prettier`, `vitest`, `jest`, `make`, `go`, `cargo`, `mvn`,
  and `gradle`. Configured additions must be operator-controlled, exact,
  structurally valid, and bounded to 200 entries per configured list, each at
  most 253 characters. Invalid entries are discarded; missing or invalid
  configuration retains fixed command and extension defaults but causes file
  and host labels to fall back. Configuration cannot disable validation.
  File segments have at most 40 ASCII alphanumeric, dot, underscore, or hyphen
  characters and must use a fixed or explicitly added extension. Names that
  resemble tokens, email, or assignments are rejected. Hosts use lowercase
  hostname-only labels, at most 253 characters, containing only ASCII
  lowercase letters, digits, dot, or hyphen, except the literal IPv6 loopback
  in D10. Do not log or publish trust sets; log counts only.

- **D10 Resolved**: New files not in the committed tree or an exact
  operator-configured allowlist use `file`, optionally with an allowed extension;
  no runtime approval is introduced. Normalize bracketed IPv6 and omit ports;
  only literal `::1` is an allowed colon-containing host. Test secret-like new
  filenames, committed and configured names, bracketed loopback, and other IPv6.

- **D11 Resolved**: Use fixed extensions `.py`, `.ts`, `.tsx`, `.js`, `.jsx`,
  `.json`, `.md`, `.txt`, `.yaml`, `.yml`, `.toml`, `.html`, `.css`, `.java`,
  `.go`, `.rs`, `.ps1`, `.sh`. Read comma-separated `ASF_MAP_EXTRA_COMMANDS`,
  `ASF_MAP_EXTRA_EXTENSIONS`, `ASF_MAP_EXTRA_HOSTS`, and `ASF_MAP_EXTRA_FILES`
  once at backend startup. Additions are bounded, validated individually, and
  cannot remove defaults or disable checks. Missing or empty values retain
  defaults; log counts only. Document configuration and restart requirement.
  `LocalRepository.list_tree` enumerates the working tree and ignores `ref`;
  use the bound workspace's committed Git tree, independently of externally
  provided refs, and fall back on failure. Preserve the existing port behavior.

- **D12 Resolved**: Operator-provided messages, reasons, and notes must never
  be map labels. Replace them with fixed event labels, and audit all operator
  pulses and legacy rejected moments. Test absence from events, snapshot, SSE,
  and UI.

- **D13 Resolved**: The existing snapshot's `hosting.url` must not use a
  stored change-request URL, whose path can contain arbitrary secrets. Rebuild
  the link only from trusted operator provider/repository configuration and a
  validated numeric PR/MR identifier; hide it when those are unavailable.

- **D14 Resolved**: Build the committed-tree allowlist in a background worker,
  never blocking the run or commands. Until an immutable, thread-safe snapshot
  becomes ready, use generic file labels with an allowed extension only; do not
  rewrite prior events. Enforce a named hard timeout and 20,000-file limit;
  failure, cancellation, or overflow makes names unavailable for the run, with
  at most one retry. Log only counts and timing, release the snapshot at run
  completion, and test slow, failed, concurrent, and oversized cases.

- **D15 Resolved**: The backend tests create temporary bare repositories.
  Override `safe.bareRepository=all` only for the pytest process and its
  children using `GIT_CONFIG_COUNT=1`, `GIT_CONFIG_KEY_0=safe.bareRepository`
  and `GIT_CONFIG_VALUE_0=all`. Remove those environment variables immediately
  afterward; do not modify Git configuration or apply the override elsewhere.
  Changing the fixture is deferred.
- **D16 Resolved**: Install `pre-commit==4.2.0` only in the current environment,
  without modifying manifests or hook configuration. Verify all configured hooks
  have specific non-branch revisions before installing their environments, then
  run `pre-commit run --files` only on 014a files. Do not use `--all-files`,
  skip hooks, or commit or push without a separate instruction.
- **D17 Resolved**: Use per-run bounded, ordered asynchronous delivery with
  progress updates dropped first, then ordinary starts and moments. Protect
  ends, errors, gates, and run lifecycle events. Count drops per run in the
  snapshot, log only numeric counts with rate limiting, enforce delivery
  deadlines and a recovering circuit breaker, and close remaining spans as
  unknown when the run ends. Tests must cover overload, stalled taps, recovery,
  accurate drop counts, and terminal span cleanup.
- **D18 Resolved**: If the queue contains only protected events, drop its oldest
  protected event, retain the newest, and increment both `droppedEvents` and
  `droppedProtectedEvents`. Expose optional numeric counters in the event and
  snapshot contracts, schema, TypeScript, and mock; warn more strongly in the
  UI when protected events are lost. Keep daemon workers hard-bounded, never
  replace a stuck worker, and pause delivery and count drops when all workers
  are stuck. Resume with new events only after a worker returns; do not spawn
  timer-driven retries. At most one recovery attempt may follow a cooldown.
  Returned workers must not write to a run no longer tracked by the hub.
  Rate-limit warnings to one per 30 seconds and log only worker/drop counts.
  Process isolation is out of scope: it would change the in-process hub
  architecture and requires separate design.
- **D19 Resolved**: A permanently blocked call may retain one immutable,
  metadata-only MapEvent per bounded daemon worker until it returns or the
  backend exits. Delivery queues and callbacks must not retain run, request,
  agent, ChangeSet, command result, or workspace objects. Use a module-level
  delivery function, release each run's queue and delivery state on completion,
  and verify run/workspace collection with weak references while a tap stalls.
- **D20 Resolved**: Represent a synthetic unknown completion with the existing
  `blocked` status and optional `outcomeUnknown=true`, valid only on end events.
  Synthesize it in snapshot/reducer, not through the delivery queue; use
  `<spanId>:end:unknown`, do not increment error counters, and replace it when
  a genuine end arrives. Render an explicit unknown indicator; older clients
  continue to see `blocked`.
- **D21 Resolved**: When all tracked runs are active and the run cap is
  reached, retain the already-tracked runs and reject telemetry for new runs.
  Report telemetry as unavailable for rejected runs rather than claiming
  complete per-run counters. No run or workspace objects may be retained by a
  stuck delivery worker.
- **D22 Resolved**: Bound the set of rejected run identifiers. After rejected
  records expire, admit new runs but explicitly warn that their drop counters
  may be incomplete; never present uncertain counters as complete.
- **D23 Resolved**: Keep the models import boundary by injecting the common
  delivery function through a models-owned port at the application assembly.
  An unconfigured port must never bypass the queue or block the real operation.

## Delivery and Verification

1. **014a**: synchronized optional contract, safe labels, per-file actions,
   real-time command spans, model actions, and regression/security tests.
   Verify all applicable gates before proceeding.
2. **014b**: numeric-only incremental parsing, bounded event emission, open-span
   progress and counter handling, interrupted/completed behavior, and tests.
   Keep the existing `TEST_PROGRESS` heartbeat independent.
3. **014c**: extend existing CommandLog, filters, selection, bounded/windowed
   rendering, safe copy, accessibility, batching/deduplication, action-aware map
   hubs, mock scenario, and dashboard tests.
4. Validate the original acceptance criteria with real-run evidence where
   available; document any blocked browser, performance, or backend checks.

Branch and commit boundaries are stacked and sequential. Existing unrelated
worktree changes must not be included in any 014 commit.
