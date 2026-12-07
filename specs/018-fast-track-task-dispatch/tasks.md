---

description: "Actionable, dependency-ordered task list for Fast-Track Task Dispatch & Direct-Branch Delivery"
---

# Tasks: Fast-Track Task Dispatch & Direct-Branch Delivery

**Input**: Design documents from `/specs/018-fast-track-task-dispatch/`
**Prerequisites**: `plan.md`, `spec.md`, `research.md`, `data-model.md`, `contracts/task-dispatch-contract.md`, `quickstart.md`

**Tests**: Required (Test-First per `.specify/memory/constitution.md` Principle X — write failing tests before implementing each story).

**Organization**: Tasks are grouped by user story in priority order so each story can be implemented and validated independently.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: User story mapping (`[US1]`, `[US2]`, `[US3]`, `[US4]`, `[US5]`)
- Exact repository-relative file paths included in every task

---

## Phase 1: Setup (Shared Constants & Workflow Definitions)

**Purpose**: Establish canonical domain constants and the two lightweight workflow definition files before touching orchestrator or API code.

- [X] T001 Create canonical `WorkflowProfile`, `DeliveryMode`, `TaskPriority`, `PRIORITY_RANK`, `WORKFLOW_TYPE_DEFAULT_PROFILE`, and `WORKFLOW_ID_BY_PROFILE` constants in `src/asf/common/constants/workflow.py`
- [X] T002 [P] Add any missing direct-push error codes (`ERR_NO_CHANGES`, `ERR_SECRET_DETECTED`) to `src/asf/common/constants/errors.py`
- [X] T003 [P] Create the `quick` workflow definition (`implement -> test`, no spec/plan/task/review/ci/merge) in `workflow-definitions/quick-fix.yaml`
- [X] T004 [P] Create the `quick-review` workflow definition (`implement -> test -> review`, test-before-review) in `workflow-definitions/quick-review.yaml`

---

## Phase 2: Foundational (Multi-Workflow Catalog & Project Config)

**Purpose**: Core infrastructure that all user stories depend on — multi-definition workflow lookup in `Orchestrator` and additive project-profile delivery/profile defaults.

**CRITICAL**: Complete this phase before starting User Story phases.

- [X] T005 [P] Write unit tests for `WorkflowCatalog` resolution, unknown workflow handling, and `resume_compat` preservation in `tests/unit/test_workflow_catalog.py`
- [X] T006 [P] Write unit tests for `delivery_mode_of()` and `default_workflow_profile_of()` validation and backward-compatible defaults in `tests/unit/test_project_config.py`
- [X] T007 Implement `WorkflowCatalog` resolving `(WorkflowDefinition, StageGraph)` per `(workflowProfile, deliveryMode)` (including `ci`/`merge` steps when `deliveryMode == "pull-request"` and omitting them for `merge-target`/`direct-push`, while preserving legacy `software-development` lookup) in `src/asf/orchestrator/workflow_catalog.py`
- [X] T008 Add `delivery_mode_of()` and `default_workflow_profile_of()` validators to `src/asf/configuration/project.py`
- [X] T009 Wire `WorkflowCatalog` into `Orchestrator` in `src/asf/orchestrator/engine.py` and `src/asf/orchestrator/run_lifecycle.py`, and load all `workflow-definitions/*.yaml` into the catalog in `src/asf/api/demo.py`

**Checkpoint**: `Orchestrator` resolves per-run `(definition, graph)` via `WorkflowCatalog` and all existing unit/integration tests remain green.

---

## Phase 3: User Story 1 - Fast-Track Execution for Small Tasks (Priority: P1) 🎯 MVP

**Goal**: Small tasks running under `quick` or `quick-review` skip `spec`, `plan`, and `task` completely (0 planning LLM calls), start directly at `implement`, preserve syntax/static/secret gates and the bounded `CODE_FIX` loop, and support test-before-review fast-path skipping in `quick-review`.

**Independent Test**: Run `pytest -q tests/unit/test_fast_track.py tests/integration/test_quick_workflow.py` and verify 0 planning LLM calls, working bounded fix retries on test failure, and `quick-review` skipping LLM review on small passing diffs.

### Tests for User Story 1 (Write First — Must Fail Before Implementation)

- [X] T010 [P] [US1] Write unit tests for deterministic synthetic `SPEC`/`PLAN`/`TASK` generation and generalized `code_loop` shapes (`implement->test` and `implement->test->review`) in `tests/unit/test_fast_track.py`
- [X] T011 [P] [US1] Write integration tests verifying end-to-end `quick` (0 planning/review calls, fix loop on failure, syntax/static gates active) and `quick-review` (test-before-review fast-path skip on small passing diff) in `tests/integration/test_quick_workflow.py`

### Implementation for User Story 1

- [X] T012 [P] [US1] Implement deterministic zero-LLM synthetic `SPEC`, `PLAN`, and single-item `TASK` (`T-1`) artifact builder in `src/asf/orchestrator/fast_track.py`
- [X] T013 [US1] Generalize `code_steps()` and `loop_graph()` to support `implement->test` (`quick`) and `implement->test->review` (`quick-review`) with `CODE_FIX -> test` transitions in `src/asf/orchestrator/code_loop.py`
- [X] T014 [US1] Update test-pass and review-pass routing for `quick` and `quick-review` step orderings in `src/asf/orchestrator/quality_routing.py`
- [X] T015 [P] [US1] Allow empty `expectedFiles` (relying on `repo_map`) when `workflowProfile` is `quick` or `quick-review` in `src/asf/agents/implement/agent.py`
- [X] T016 [P] [US1] Allow empty `expectedFiles` when `workflowProfile` is `quick` or `quick-review` in `src/asf/agents/fix/agent.py`
- [X] T017 [US1] Pre-seed synthetic artifacts during `start_execution` in `src/asf/orchestrator/run_lifecycle.py` and pass pre-seeded artifacts on code-step dispatch in `src/asf/orchestrator/engine.py`
- [X] T018 [US1] Validate `workflowProfile` and normalize `skipApprovals` against the selected workflow definition in `src/asf/api/service/commands.py`

**Checkpoint**: User Story 1 (`quick` and `quick-review`) is independently functional and passes all unit/integration tests.

---

## Phase 4: User Story 3 - Mutually Exclusive Delivery Modes & Consistent Branch Tracking (Priority: P1)

**Goal**: Eliminate branch-name mismatches in `await-merge` and prevent duplicate local merge/push after a pull request has already been merged by routing every run through exactly one explicit `deliveryMode` (`pull-request`, `merge-target`, or `direct-push`).

**Independent Test**: Run `pytest -q tests/unit/test_hosting_actions.py tests/integration/test_ci_push_state.py` and verify `await-merge` queries `metadata["branchName"]` and `pull-request` never triggers `run_post_test_integration`.

### Tests for User Story 3 (Write First — Must Fail Before Implementation)

- [X] T019 [P] [US3] Write unit tests verifying `await_merge` queries `request.metadata["branchName"]` (matching `run_pipeline`) and falls back to `branch_for_task` only when metadata is absent in `tests/unit/test_hosting_actions.py`
- [X] T020 [P] [US3] Write integration tests verifying all delivery-mode combinations (`pull-request` with both `full` and `quick` runs `ci`/`merge` and skips `post_test_integration`; `merge-target` runs local merge/push without PR polling; invalid `deliveryMode` is rejected with 422) in `tests/integration/test_ci_push_state.py`

### Implementation for User Story 3

- [X] T021 [US3] Fix `await_merge` to resolve the branch via `_branch_name(request)` instead of `branch_for_task(request.task_id)` in `src/asf/integrations/hosting/actions.py`
- [X] T022 [US3] Resolve and validate `deliveryMode` (task override -> project default -> safe backward-compatible default) in `src/asf/api/service/commands.py` and persist it in `src/asf/orchestrator/run_lifecycle.py`
- [X] T023 [US3] Gate `maybe_run_post_test_integration` strictly by `deliveryMode` so `pull-request` exits cleanly as a no-op while `merge-target` runs the existing local merge-and-push flow in `src/asf/orchestrator/ci_push_state.py`

**Checkpoint**: All branch-tracking and delivery-mode collision bugs are fixed and verified independently.

---

## Phase 5: User Story 2 - Direct-to-Target-Branch Delivery Without Creating a New Branch (Priority: P1)

**Goal**: Enable `direct-push` runs to work directly on the selected `targetBranch` (no feature branch, no worktree), fail closed if the repo is on the wrong branch / dirty / diverged, stage only `ChangeSet` paths after tests pass, scan for secrets, commit & push directly without `--force`, revert cleanly on pre-commit failure/cancel, and retain the local commit + alert Teams on post-commit push failure.

**Independent Test**: Run `pytest -q tests/unit/test_direct_push.py tests/integration/test_direct_push.py` against a local bare Git remote covering happy path, wrong-branch fail-closed, dirty-tree fail-closed, pre-commit revert, secret-scan block, and post-commit push failure with Teams alert.

### Tests for User Story 2 (Write First — Must Fail Before Implementation)

- [X] T024 [P] [US2] Write unit tests for `direct_push_preflight` (wrong branch fail-closed, dirty working tree, missing/diverged remote) and `direct_commit_and_push` (exact `git add -- <paths>`, secret scan block, empty changeset refusal, non-force push + remote SHA verification) in `tests/unit/test_direct_push.py`
- [X] T025 [P] [US2] Write integration tests with a real local bare Git remote verifying 0 feature branches created, exact-file commit + remote push verification, clean `RunJournal` revert on test failure/cancel, and local-commit retention + Teams notification on push rejection in `tests/integration/test_direct_push.py`

### Implementation for User Story 2

- [X] T026 [US2] Implement `DirectPushRequest`, `DirectPushResult`, `direct_push_preflight`, and `direct_commit_and_push` (reusing `target_branch_lock`, `_fetch_and_check_origin`, `_verify_pushed_sha`, `scan_secrets`, `redact_text`) in `src/asf/tools/direct_push.py`
- [X] T027 [US2] Add per-run direct-workspace override so `direct-push` runs execute in the project folder under `RunJournal` without creating a worktree in `src/asf/tools/local.py`, and set `branch_name=None` for `direct-push` runs in `src/asf/orchestrator/run_lifecycle.py`
- [X] T028 [US2] Validate `direct-push` prerequisites (Git repo + `targetBranch` required) and invoke `direct_push_preflight` before dispatching in `src/asf/api/service/commands.py`
- [X] T029 [US2] Dispatch `deliveryMode == "direct-push"` inside `maybe_run_post_test_integration` (recording `directPreflight`/`directCommit`/`directPush` steps, retaining local commit + setting `pushed_commit_sha` + failing run on push error) in `src/asf/orchestrator/ci_push_state.py`
- [X] T030 [US2] Include retained `pushed_commit_sha`, `target_branch`, and redacted manual recovery guidance (`git pull --rebase && git push` / `git reset HEAD~1`) in terminal Teams failure alerts in `src/asf/integrations/teams/report_notifier.py`
- [X] T031 [US2] Guard oversized auto-split runs so child parts default to `full` profile and refuse silent `direct-push` unless explicitly confirmed in `src/asf/api/service/commands.py`

**Checkpoint**: User Stories 1, 2, and 3 (all P1 stories) work end-to-end — small tasks can run `implement -> test -> commit & push` directly on the target branch safely.

---

## Phase 6: User Story 4 - Safe Direct-Mode Concurrency & Priority-Aware Dispatch Queue (Priority: P2)

**Goal**: Prevent overlapping direct-workspace / `direct-push` runs on the same project while allowing cross-project parallelism, and sort queued runs within each lane by `CRITICAL > HIGH > MEDIUM > LOW`.

**Independent Test**: Run `pytest -q tests/unit/test_run_queue.py tests/integration/test_direct_concurrency.py` and verify strict priority dispatch order and per-project serialization for direct-mode runs.

### Tests for User Story 4 (Write First — Must Fail Before Implementation)

- [X] T032 [P] [US4] Write unit tests for `RunQueue` priority ordering (`CRITICAL > HIGH > MEDIUM > LOW`, FIFO tie-break, `resume` lane ahead of `new`) and `exclusive_project` readiness filtering in `tests/unit/test_run_queue.py`
- [X] T033 [P] [US4] Write integration tests verifying two `direct` / `direct-push` runs on Project A serialize cleanly (including when Run A is parked in `ESCALATED` or `PAUSED` while still holding the working tree) while a concurrent run on Project B starts immediately in `tests/integration/test_direct_concurrency.py`

### Implementation for User Story 4

- [X] T034 [US4] Add `priority` and `exclusive_project` fields to `Admission` and `QueueEntry` and update `QueueEntry.sort_key` to `(lane_rank, priority_rank, sequence)` in `src/asf/api/service/queue.py`
- [X] T035 [US4] Enforce per-project `exclusive_project` serialization in `QueueMixin._claim_locked` via `pop_ready(ready=...)` (blocking when any non-terminal direct/direct-push run—including `RUNNING`, `ESCALATED`, or `PAUSED`—holds the same `project_id`) and report `reason="workspace-busy"` in `src/asf/api/service/queue.py`
- [X] T036 [US4] Expose `workflowProfile`, `deliveryMode`, `priority`, and `exclusiveProject` in workflow and queue API views in `src/asf/api/service/queries.py`

**Checkpoint**: Queue honors task priority and protects direct-mode repositories from concurrent corruption.

---

## Phase 7: User Story 5 - Dashboard Controls, Tier Mapping & Telemetry (Priority: P3)

**Goal**: Surface `workflowProfile` and `deliveryMode` in the Dashboard `TaskForm` (with `bug-fix -> quick`, `refactoring -> quick-review`, `feature-development -> full` auto-preselect and safe `direct-push` warning), allow project-level defaults in `ProjectForm`, and emit measurable run telemetry.

**Independent Test**: Run `pytest -q tests/unit/test_run_report_telemetry.py` and `npm test` in `apps/dashboard` verifying form pre-selection, manual override, `direct-push` warning banner, and telemetry output.

### Tests for User Story 5 (Write First — Must Fail Before Implementation)

- [X] T037 [P] [US5] Write unit tests verifying telemetry fields (`workflowProfile`, `deliveryMode`, `totalModelCalls`, `planningSkipped`, `reviewSkipped`, `durationSeconds`) in `tests/unit/test_run_report_telemetry.py`
- [X] T038 [P] [US5] Write Dashboard component tests for `TaskForm` (`workflowType -> workflowProfile` pre-selection, 1-click override, `direct-push` warning banner, hiding `skipApprovals` in non-`full` profiles) in `apps/dashboard/src/components/tasks/TaskForm.test.tsx`

### Implementation for User Story 5

- [X] T039 [P] [US5] Create canonical frontend workflow profile, delivery mode, and `WORKFLOW_TYPE_DEFAULT_PROFILE` constants in `apps/dashboard/src/constants/workflow.ts`
- [X] T040 [P] [US5] Add `workflowProfile`, `deliveryMode`, `defaultWorkflowProfile`, and `telemetry` fields to TypeScript interfaces in `apps/dashboard/src/types/task.ts` and `apps/dashboard/src/types/project.ts`
- [X] T041 [US5] Add `workflowProfile` and `deliveryMode` controls, `workflowType` pre-select, `direct-push` warning banner, and conditional `SkipApprovals` visibility in `apps/dashboard/src/components/tasks/TaskForm.tsx`
- [X] T042 [US5] Add optional `deliveryMode` and `defaultWorkflowProfile` project settings in `apps/dashboard/src/components/projects/ProjectForm.tsx`
- [X] T043 [US5] Compute and emit `workflowProfile`, `deliveryMode`, `totalModelCalls`, `planningSkipped`, `reviewSkipped`, and `durationSeconds` telemetry in `src/asf/orchestrator/run_report.py` and surface them in `src/asf/api/service/queries.py`

**Checkpoint**: All 5 user stories are complete, tested, and wired end-to-end across backend and Dashboard.

---

## Phase 8: Polish & Full Verification Gates

**Purpose**: Cross-cutting backward-compatibility verification, code-structure compliance audit, and running all mandatory repository gates before PR/merge.

- [X] T044 [P] Run and extend historical run load/resume compatibility tests to confirm zero regressions on legacy `software-development` runs in `tests/unit/test_resume_compat.py`
- [X] T045 Audit all new and modified Python/TS files against Constitution Principle I (<=30 lines/fn, <=4 params, <=500 lines/file, explicit braces/newlines, WHY-only comments) and Principle V (zero unexplained hardcoded domain literals) across `src/asf/` and `apps/dashboard/src/`
- [X] T046 Run all Python and security verification gates (`ruff check src tests harness`, `ruff format --check src tests harness`, `mypy src`, `bandit -c .bandit -r src -q`, `pytest -q`, `python scripts/check_code_structure.py --baseline .code-structure-baseline.json`, `gitleaks git --redact .`) per `specs/018-fast-track-task-dispatch/quickstart.md`
- [X] T047 Run all Dashboard verification gates (`npm run build`, `npm test`, `npm run lint`, `npm run format:check`) in `apps/dashboard/`

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1 (Setup)**: Starts immediately; T002, T003, T004 run in parallel after T001.
- **Phase 2 (Foundational)**: Depends on Phase 1; BLOCKS all user stories.
- **Phase 3 (US1 — Fast-Track `quick`/`quick-review`)**: Depends on Phase 2.
- **Phase 4 (US3 — Delivery Modes & `await-merge` Fix)**: Depends on Phase 2 (can run in parallel with Phase 3).
- **Phase 5 (US2 — `direct-push` Delivery)**: Depends on Phase 4 (uses delivery-mode dispatch in `ci_push_state.py`) and integrates cleanly with Phase 3 (`quick`).
- **Phase 6 (US4 — Queue Priority & Direct Serialization)**: Depends on Phase 2 (and reads `deliveryMode` from Phase 4/5).
- **Phase 7 (US5 — Dashboard UI & Telemetry)**: Depends on Phase 3, Phase 4, Phase 5, and Phase 6 API contracts.
- **Phase 8 (Polish & Gates)**: Depends on all desired stories completing.

### Parallel Opportunities

- **Phase 1**: T002, T003, T004 in parallel.
- **Phase 2**: T005 and T006 in parallel; T007 and T008 in parallel.
- **Phase 3 (US1)**: T010 + T011 (tests) in parallel; T012 + T015 + T016 (implementation) in parallel.
- **Phase 4 (US3)**: T019 + T020 in parallel.
- **Phase 5 (US2)**: T024 + T025 in parallel.
- **Phase 6 (US4)**: T032 + T033 in parallel.
- **Phase 7 (US5)**: T037 + T038 (tests) and T039 + T040 (frontend constants/types) in parallel.

### Parallel Example: User Story 1

```text
# Tests first (parallel):
T010 [P] [US1] tests/unit/test_fast_track.py
T011 [P] [US1] tests/integration/test_quick_workflow.py

# Independent implementation modules (parallel):
T012 [P] [US1] src/asf/orchestrator/fast_track.py
T015 [P] [US1] src/asf/agents/implement/agent.py
T016 [P] [US1] src/asf/agents/fix/agent.py
```

---

## Implementation Strategy

### MVP First (P1 Core: Phases 1–5)

1. Complete **Phase 1 (Setup)** + **Phase 2 (Foundational)**.
2. Complete **Phase 3 (US1 — `quick` & `quick-review`)** → Validate 0 planning LLM calls.
3. Complete **Phase 4 (US3 — Delivery mode separation & `await-merge` fix)** → Validate clean delivery routing.
4. Complete **Phase 5 (US2 — `direct-push` on target branch)** → Validate end-to-end `implement -> test -> commit & push` directly on target branch.
5. Complete **Phase 6 (US4 — Queue priority & direct concurrency)** + **Phase 7 (US5 — Dashboard UI & telemetry)** + **Phase 8 (Full Verification Gates)**.

### Notes

- Stage and commit files individually (never `git add -A`), keeping pre-existing `017-fix-history-compaction-window` working-tree files separate from `018-fast-track-task-dispatch` commits.
- Mark completed tasks `[x]` (or `[~]` while unpushed) as each checkpoint passes its test suite.
