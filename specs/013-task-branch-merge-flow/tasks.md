---
description: "Implementation tasks for task branch selection, CI-gated merge, and Teams reporting"
---

# Tasks: Task Branch Selection, Working-Branch CI Gate, Post-CI Merge & Teams Report

**Input**: `spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/api.md`, and `quickstart.md` in `specs/013-task-branch-merge-flow/`.

**Format**: `[ID] [P?] [Story?] Description`. `[P]` indicates independent work on different files after its prerequisites are complete.

## Phase 1: Setup

- [X] T001 Inspect and reconcile existing branch, CI, Teams, retry, and status implementations with this feature before extending them in `src/asf/tools/worktree.py`, `src/asf/integrations/hosting/ci_gate.py`, `src/asf/integrations/teams/workflow.py`, and `src/asf/orchestrator/engine.py`.
- [X] T002 Record and resolve design inconsistencies before implementation in `specs/013-task-branch-merge-flow/plan.md`, `specs/013-task-branch-merge-flow/research.md`, and `specs/013-task-branch-merge-flow/data-model.md`: do not store webhook secrets in project YAML; ensure serialization covers multiple processes and the shared worktree, not just an in-process per-branch lock; define fail-closed behavior for local/remote target divergence and checks that have not appeared yet.

## Phase 2: Foundational

- [X] T003 Add or reuse canonical integration-step identifiers, failure codes, and the CI timeout default in `src/asf/common/constants/errors.py` and `src/asf/common/constants/limits.py`.
- [X] T004 Validate project-level required checks and CI timeout bounds, and reference Teams credentials only through an existing secret mechanism or environment reference in `src/asf/configuration/project.py` and `src/asf/integrations/teams/config.py`.
- [X] T005 Persist branch, verified SHA, integration step, and Teams delivery state with backward-compatible loading of existing runs in `src/asf/orchestrator/execution.py`.
- [X] T006 Add warning-completion state and consistent terminal transitions in `src/asf/state_machine/status.py`, `src/asf/state_machine/graph.py`, and `src/asf/state_machine/triggers.py`.
- [X] T007 Cover configuration validation, old execution deserialization, and terminal state transitions in `tests/unit/test_configuration.py`, `tests/unit/test_state_machine_graph.py`, and `tests/unit/test_state_machine_transitions.py`.

**Checkpoint**: Shared configuration, state, and wire-compatible status definitions are ready.

## Phase 3: User Story 1 - Select project and target branch (P1, MVP)

**Goal**: Discover local branches and submit the selected branch as both base and target.

**Independent test**: Exercise branch discovery with multiple branches, detached HEAD and non-Git paths; switch projects while a request is pending and verify the submitted selection.

- [X] T008 [P] [US1] Test branch discovery for packed and local refs, detached HEAD, non-Git and inaccessible paths, unknown projects, unsafe input, and sanitized failures in `tests/unit/test_branch_discovery.py`.
- [X] T009 [P] [US1] Test stale project responses, selection defaults, and submission for single and bulk runs in `apps/dashboard/tests/taskBranchSelection.test.ts`.
- [X] T010 [US1] Implement bounded, argv-only local branch discovery and sanitized errors in `src/asf/tools/branch_integration.py`.
- [X] T011 [US1] Expose `GET /projects/{project_id}/branches` and validate selected local refs and matching base/target values on run creation in `src/asf/api/app.py`, `src/asf/api/service/queries.py`, and `src/asf/api/service/commands.py`.
- [X] T012 [US1] Extend project and run contract types and the HTTP and mock APIs for branch listing and single/bulk run payloads in `apps/dashboard/src/types/project.ts`, `src/types/task.ts`, `apps/dashboard/src/services/api/contract.ts`, `apps/dashboard/src/services/api/httpApi.ts`, and `apps/dashboard/src/services/api/mockApi.ts`.
- [X] T013 [US1] Add branch selection, detached-HEAD explicit choice, safe unavailable/error states, and stale-response protection to `apps/dashboard/src/components/tasks/TaskForm.tsx`.
- [X] T014 [US1] Verify endpoint and single/bulk run payload behavior, including nonexistent or invalid refs, in `tests/integration/test_api_chain.py`.

**Checkpoint**: Branch selection is independently usable without enabling automatic integration.

## Phase 4: User Story 2 - Isolated branch lifecycle (P1)

**Goal**: Create a unique per-run working branch, preserve it for resume, and allocate a new one for retry.

**Independent test**: Create a run at a selected base, resume it, retry it, and reject unexpected branch collisions without modifying existing refs.

- [X] T015 [P] [US2] Test valid and hostile task identifiers, selected-base ancestry, run ownership, pre-existing refs, resume, and retry in `tests/unit/test_tools_worktree.py` and `tests/integration/test_orchestrator_resume_failed.py`.
- [X] T016 [US2] Reuse or extend safe `asf/<task-slug>-<run-id>` naming and validate refs without overwriting existing branches in `src/asf/tools/worktree_retention.py` and `src/asf/tools/worktree.py`.
- [X] T017 [US2] Preserve the correct existing run and branch on resume; create a fresh run and branch on retry, preserving uncommitted work and ownership checks in `src/asf/orchestrator/engine.py` and `src/asf/api/service/commands.py`.
- [X] T018 [US2] Persist and expose the selected base, target, and working branch across run creation and resume in `src/asf/orchestrator/execution.py` and `src/asf/api/service/queries.py`.

**Checkpoint**: Lifecycle can be tested using a local repository without CI or remote integration.

## Phase 5: User Story 3 - Push, CI gate, merge, and target push (P1)

**Goal**: Integrate only the locally tested, CI-verified working commit and preserve accurate partial state.

**Independent test**: Use temporary Git repositories with a bare origin and fake CI to verify the complete order, drift re-verification, and each fail-closed path.

- [X] T019 [P] [US3] Test required-check matching, exact SHA, empty and pending checks, failures, unavailable providers, pagination and timeout using fake transports in `tests/unit/test_ci_gate.py`.
- [X] T020 [P] [US3] Test safe Git push and merge for clean and dirty trees, conflicts, target drift, divergent refs, unexpected ref names, concurrent processes, and no force push in `tests/unit/test_branch_integration.py`.
- [X] T021 [P] [US3] Test the full ordered pipeline, re-test and re-CI after drift, unverified working-branch changes, target push rejection, and persisted partial state in `tests/integration/test_branch_ci_merge_flow.py`.
- [X] T022 [US3] Extend hosting provider interfaces and GitHub/GitLab adapters to retrieve the complete check or pipeline results for the exact working commit in `src/asf/integrations/hosting/ports.py`, `src/asf/integrations/hosting/github.py`, and `src/asf/integrations/hosting/gitlab.py`.
- [X] T023 [US3] Implement bounded polling with configured required checks, no-check and pending fail-closed behavior, explicit failure classification, and configurable timeout in `src/asf/integrations/hosting/ci_gate.py`.
- [X] T024 [US3] Implement working-branch push and record the actual pushed SHA without force or shell interpolation in `src/asf/integrations/hosting/git_push.py` and `src/asf/tools/branch_integration.py`.
- [X] T025 [US3] Implement safe target fetch and drift detection; merge the selected target into the working branch without overwriting local work and require a new local test, push, and CI cycle in `src/asf/tools/branch_integration.py`.
- [X] T026 [US3] Serialize integration across processes and shared worktrees; verify target and working refs again at integration time and merge only the verified commit in `src/asf/tools/branch_integration.py`.
- [X] T027 [US3] Push target non-force to `origin`, preserve the local merged state on failure, and report actionable sanitized partial-state diagnostics in `src/asf/tools/branch_integration.py` and `src/asf/integrations/hosting/git_push.py`.
- [X] T028 [US3] Integrate the ordered test, working push, CI, drift loop, merge, and target push with persisted stage transitions and fail-closed resume behavior in `src/asf/orchestrator/engine.py`, `src/asf/orchestrator/ci_push_state.py`, and `src/asf/orchestrator/execution.py`.
- [X] T029 [US3] Expose stage states, failure codes, branch names, and pushed and verified SHAs through workflow views in `src/asf/api/service/queries.py`, `apps/dashboard/src/types/workflow.ts`, and `apps/dashboard/src/lib/workflowStatus.ts`.

**Checkpoint**: CI failures never merge; a rejected target push remains a failure with an explicit unpushed local merge.

## Phase 6: User Story 4 - Teams report (P2)

**Goal**: Report terminal success and failure with What / Why / How / Risk and truthful delivery status.

**Independent test**: Use a fake Teams transport to verify successful and failed outcomes, secret/path redaction, and failed delivery after a successful target push.

- [X] T030 [P] [US4] Test report content and rejected or redacted secret and path inputs with fake Teams transport in `tests/unit/test_teams_report.py`.
- [X] T031 [P] [US4] Test terminal success, blocked, failure, delivery failure, and successful target push followed by warning completion in `tests/integration/test_teams_report_flow.py`.
- [X] T032 [US4] Build and send the report through existing Teams integration and shared secret scanning/redaction, with validated configuration and safe error handling in `src/asf/integrations/teams/report_notifier.py` and `src/asf/integrations/teams/workflow.py`.
- [X] T033 [US4] Dispatch reporting once per terminal outcome and persist delivery status; use `COMPLETED_WITH_WARNINGS` only after successful merge and target push when delivery fails in `src/asf/orchestrator/engine.py` and `src/asf/orchestrator/execution.py`.
- [X] T034 [US4] Expose notification status and warning-completion presentation in `src/asf/api/service/queries.py`, `apps/dashboard/src/types/workflow.ts`, and `apps/dashboard/src/lib/workflowStatus.ts`; cover serialization and UI classification in `apps/dashboard/tests/workflowStatus.test.ts`.

**Checkpoint**: Report delivery failure never undoes integration or masks an earlier workflow failure.

## Final Phase: Polish & cross-cutting validation

- [X] T035 Document project CI configuration, `origin`, branch protection, Teams secret references, terminal outcomes, and manual recovery in `docs/RUNBOOK.md` and `.env.example`.
- [X] T036 Run the targeted backend and dashboard scenarios in `specs/013-task-branch-merge-flow/quickstart.md`; record exact results and any unavailable tooling there.
- [X] T037 Run repository Python, structure, security, secrets, and dashboard verification gates from `.specify/memory/constitution.md`; document actual outcomes and blockers in `specs/013-task-branch-merge-flow/quickstart.md`.

## Dependencies & execution order

- T001 -> T002 -> foundation T003-T007. Resolve T002 before committing to the affected security or concurrency design.
- US1 depends on the foundation; its implementation follows its tests and discovery service before the API and dashboard integration.
- US2 depends on the foundation and US1's persisted selected refs. Lifecycle tests can use controlled fixtures independently of the dashboard.
- US3 depends on US2's working branch and US1's target selection. Provider and Git tests can be written in parallel; the ordered orchestrator flow depends on those components.
- US4 depends on the terminal integration state from US3. Report formatting and its unit tests can be developed with fixtures before end-to-end integration.
- Final validation follows all implemented stories. Tasks sharing files must not be edited in parallel.

## Parallel examples

- US1: T008 and T009 cover backend and dashboard test files independently.
- US2: After T016, separately exercise branch creation and resume/retry using the distinct tests in T015.
- US3: T019, T020, and T021 build independent test suites with fake provider and isolated Git fixtures.
- US4: T030 and T031 cover report formatting and terminal workflow delivery separately.

## Implementation strategy

Deliver US1 as the selection-only MVP, then US2 branch isolation, US3 gated integration, and US4 reporting. Validate each checkpoint before enabling the next stage. Do not equate a working-branch CI pass with a pass for a newly created target merge commit.
