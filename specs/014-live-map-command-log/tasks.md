---
description: "Tasks for Live Map action events, test progress, and Command Log"
---

# Tasks: Live Map and Command Log

**Input**: [spec.md](./spec.md) and [plan.md](./plan.md).

**Status**: 014a in progress; owner decisions are recorded.
`[ ]` pending; `[~]` implemented locally and unpushed; `[!]` awaiting an
owner decision; `[x]` requires a commit hash as specified in the workflow.

## Phase 1: Setup and decisions

- [~] T001 Confirm branch and preserve unrelated changes in `specs/014-live-map-command-log/plan.md`.
- [~] T002 Record owner-approved optional callbacks and fail-closed label rules D1 in `specs/014-live-map-command-log/plan.md` (resolved; awaiting commit).
- [~] T003 Record owner-approved bounded line counting D2 in `specs/014-live-map-command-log/plan.md` (resolved; awaiting commit).
- [~] T004 Record the no-test-names policy D3 in `specs/014-live-map-command-log/spec.md` (resolved; awaiting commit).
- [~] T005 Record the optional timeout contract D4 in `specs/014-live-map-command-log/plan.md` (resolved; awaiting commit).
- [~] T006 Record the `node:test` runner and manual UI validation D5 in `specs/014-live-map-command-log/plan.md` (resolved; awaiting commit).
- [~] T028 Record owner-approved bounded preimage capture and nonblocking diff D6 in `specs/014-live-map-command-log/plan.md` (resolved; awaiting commit).
- [~] T029 Record metadata-update reducer/counter rules D7 in `specs/014-live-map-command-log/plan.md` (resolved; awaiting commit).
- [~] T030 Record the optional metadata-update discriminator D8 in `specs/014-live-map-command-log/plan.md` (resolved; awaiting commit).
- [~] T031 Record the owner-approved allowlist policy D9 in `specs/014-live-map-command-log/plan.md` (resolved; awaiting commit).
- [~] T032 Record the owner-approved new-file and IPv6 loopback policy D10 in `specs/014-live-map-command-log/plan.md` (resolved; awaiting commit).
- [~] T033 Record the owner-approved extensions and configuration source D11 in `specs/014-live-map-command-log/plan.md` (resolved; awaiting commit).
- [~] T034 [US1] Replace free-form operator and legacy moment labels with fixed safe labels and test all map boundaries.
- [~] T035 [US1] Reconstruct snapshot hosting links from trusted configuration and a validated numeric identifier under D13.
- [~] T036 [US1] Build and release committed-tree allowlists asynchronously under D14.
- [~] T037 Run the full backend gate with the process-scoped Git setting approved in D15 (2,857 passed, 13 skipped, 478 subtests passed).
- [~] T038 Run pre-commit on 014a files using the pinned local tool and hook under D16.
- [~] T039 Record the owner-approved D17 delivery and overflow policy.
- [~] T040 Record the owner-approved D18 overflow and bounded-worker policy.
- [~] T041 Record the owner-approved D19 bounded-retention policy.
- [~] T042 Implement and test D17-D19 bounded event delivery, counters, recovery, and terminal cleanup.
- [~] T043 Record the owner-approved D20 backward-compatible unknown-completion policy.
- [~] T044 Implement and test D20 unknown completions in snapshot, reducer, counters, and UI.
- [~] T045 Apply the D9 command allowlist to error details and logs; audit related error paths.
- [~] T046 Record D21 run-cap overflow and counter-retention policy (resolved; awaiting commit).
- [~] T047 Record D22 bounded rejection-tracking policy (resolved; awaiting commit).
- [~] T048 Record D23 models-owned delivery port and assembly injection (resolved; awaiting commit).
- [~] T049 Wire and test the D23 delivery port without bypassing the worker (awaiting commit).

## Phase 2: 014a - Action contract and events (US1)

**Goal**: Describe real actions as safe, backwards-compatible metadata without
changing the underlying operation.

**Independent test**: Contract/compatibility, per-action spans, ordered file
application, real-time command starts, synthetic-secret rejection, and injected
telemetry failures.

- [~] T007 [US1] Add contract and validation tests in `tests/unit/test_map_events.py`.
- [~] T008 [US1] Add action, per-file, batch, label privacy, and fail-safe tests in `tests/unit/test_map_wrap.py` and relevant sandbox tests.
- [~] T009 [US1] Add optional action and numeric fields and validators in `src/asf/contracts/map_events.py`.
- [~] T010 [US1] Regenerate `contracts/schemas/map-event.schema.json` and synchronize `apps/dashboard/src/types/map.ts` and `apps/dashboard/src/services/api/mockApi.ts`.
- [~] T011 [US1] Apply the approved instrumentation approach to `src/asf/tools/map_wrap.py`, `src/asf/tools/changeset_apply.py`, and `src/asf/tools/local.py`.
- [~] T012 [US1] Mark model spans as thinking in `src/asf/models/map_tap.py`.
- [~] T013 [US1] Harden map-visible labels using the existing security mechanisms in `src/asf/contracts/map_events.py` and `src/asf/agents/_shared/security.py`.
- [~] T014 [US1] Run applicable tests, pre-commit, and required repository gates; record exact outcomes and commit hash in `specs/014-live-map-command-log/tasks.md` (awaiting commit).

## Phase 3: 014b - Truthful test progress (US2)

**Goal**: Emit numeric-only measured test progress while preserving the existing
test heartbeat and operation behavior.

**Independent test**: Replay pass/fail/skip, quiet/verbose, and timeout fixtures;
verify nondecreasing measured values, throttling, safe output, and span updates.

- [ ] T015 [US2] Add representative parser and throttle tests in `tests/unit/test_test_progress.py` and existing sandbox tests.
- [ ] T016 [US2] Add open-span progress and counter regression tests in `tests/unit/test_map_hub.py` and `apps/dashboard/tests/mapBoard.test.ts`.
- [ ] T017 [US2] Implement numeric-only incremental test output parsing in `src/asf/tools/test_progress.py`.
- [ ] T018 [US2] Connect fail-safe throttled progress to running commands in `src/asf/tools/local_process.py`, `src/asf/tools/local.py`, and `src/asf/tools/map_wrap.py`.
- [ ] T019 [US2] Update open spans and counters without inventing events in `src/asf/api/service/map_hub.py` and `apps/dashboard/src/lib/mapBoard.ts`.
- [ ] T020 [US2] Run applicable tests, pre-commit, and required repository gates; record exact outcomes and commit hash in `specs/014-live-map-command-log/tasks.md`.

## Phase 4: 014c - Command Log and map (US3)

**Goal**: Provide safe and responsive live action visibility using the existing
CommandLog, preserving compatibility and accessibility.

**Independent test**: Simulate the full run, exercise filters, selection, copy,
scrolling, bounded history, reconnect, reduced motion, and keyboard navigation.

- [ ] T021 [US3] Add board, deduplication, ordering, grouping, and limit tests in `apps/dashboard/tests/mapBoard.test.ts` and `apps/dashboard/tests/commandLogUtils.test.ts`.
- [ ] T022 [US3] Extend the existing `apps/dashboard/src/features/liveMap/components/CommandLog/` component, styles, hooks, and utilities.
- [ ] T023 [US3] Integrate selection and batching in `apps/dashboard/src/pages/LiveMap/LiveMapPage.tsx` and `apps/dashboard/src/pages/LiveMap/useLiveMapData.ts`.
- [ ] T024 [US3] Add action-aware hubs and preserve motion/accessibility constraints in `apps/dashboard/src/components/livemap/MapCanvas.tsx` and `apps/dashboard/src/styles/global.css`.
- [ ] T025 [US3] Add a metadata-only simulated run in `apps/dashboard/src/services/api/mockApi.ts`.
- [ ] T026 [US3] Run dashboard tests, browser checks, pre-commit, and required repository gates; record exact outcomes and commit hash in `specs/014-live-map-command-log/tasks.md`.

## Final acceptance

- [ ] T027 Verify real-run latency, real pytest progress, secret non-disclosure, legacy data, and all requested acceptance criteria; record evidence and remaining risks in `specs/014-live-map-command-log/plan.md`.

## Dependencies and execution order

- T007-T014 form 014a, following the
  recorded decisions.
- T014 must be green before T015-T020 (014b); T020 must be green before
  T021-T026 (014c). Final acceptance follows all three increments.
- Tasks touching shared files execute sequentially. Do not treat uncommitted
  prior CommandLog work as a completed 014 task.
