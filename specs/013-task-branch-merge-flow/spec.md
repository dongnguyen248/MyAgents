# Feature Specification: Task Branch Selection, Working-Branch CI Gate, Post-CI Merge & Teams Report

**Feature Branch**: `013-task-branch-merge-flow`

**Created**: 2026-12-01

**Status**: Ready for Planning

**Input**: User description: "1. Select project and targetBranch on Dashboard. 2. Create task and working branch from targetBranch (`asf/<task-slug>-<run-id>`; resume reuses branch, retry creates new branch). 3. Run spec -> plan -> tasks -> implement -> test. 4. Only when local tests pass, push working branch to origin. 5. Monitor CI gate (project-configured required checks + provider checks, 15m configurable timeout) for that exact commit on the working branch. 6. Only when CI gate passes, merge working branch into local targetBranch then push targetBranch to origin (no auto PR/MR; if targetBranch moved during CI, merge targetBranch into working branch and re-run test + CI). 7. Send What / Why / How / Risk Teams report on both success and failure (if Teams fails post-merge, keep merge, mark completed with warnings, no rollback)."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Select Project and `targetBranch` on the Dashboard (Priority: P1)

As an operator creating a new task for a project, I want the New Task form to automatically load the project repository's existing local branches and let me select `targetBranch` (defaulting to the currently checked-out branch), so that new runs start from a real, verified branch instead of an assumed `main` branch.

**Why this priority**: Hardcoding `main` fails on repositories using `master` or active feature branches, blocking both initial runs and resumes.

**Independent Test**: Select a Git-backed project in the New Task form, verify local branches load with the checked-out branch pre-selected, switch projects mid-load to confirm stale responses are discarded, submit a task, and verify the run persists the selected branch as both `baseRef` and `targetBranch`.

**Acceptance Scenarios**:

1. **Given** a Git-backed project with local branches `master` (checked out) and `feature-x`, **When** an operator selects that project in the New Task form, **Then** the selector lists `master` and `feature-x` with `master` selected by default.
2. **Given** an operator selects `feature-x` and submits a task, **When** the run is created, **Then** the run persists `feature-x` as both `baseRef` and `targetBranch` without falling back to `main`.
3. **Given** an operator switches from Project A to Project B while Project A's branch list is still loading, **When** Project A's response arrives late, **Then** the stale response is discarded and only Project B's branches are shown.
4. **Given** a project in detached `HEAD`, **When** its branches are loaded, **Then** all local branches are listed with no invalid default selected.
5. **Given** a project with no Git repository, **When** an operator selects it, **Then** the UI indicates no Git repository is available without claiming Git branch integration will run.

---

### User Story 2 - Isolated Working Branch Creation, Resume, and Retry (Priority: P1)

As an operator running, resuming, or retrying tasks, I want each run to execute on an isolated working branch named `asf/<task-slug>-<run-id>` created from `targetBranch`, where Resume reuses the run's existing branch and Retry creates a new run with a new branch, so that runs never overwrite each other's branches or pollute `targetBranch`.

**Why this priority**: Per-run `asf/<task-slug>-<run-id>` isolation prevents branch collisions across retries and resumes while protecting `targetBranch` until both local tests and remote CI pass.

**Independent Test**: Start a run `run-1` for task `calc` from `master` -> branch `asf/calc-run-1` is created; resume `run-1` -> reuses `asf/calc-run-1`; retry -> creates `run-2` with `asf/calc-run-2` without touching `asf/calc-run-1`.

**Acceptance Scenarios**:

1. **Given** a task with slug `calc` and run ID `run-1` started from `baseRef = master`, **When** workspace execution begins, **Then** it creates working branch `asf/calc-run-1` at `master` without modifying `master`.
2. **Given** a failed run whose branch `asf/calc-run-1` already exists, **When** an operator resumes that run, **Then** it reuses `asf/calc-run-1` without overwriting or resetting it from scratch.
3. **Given** an operator retries a finished task, **When** a new run `run-2` starts, **Then** it creates a new branch `asf/calc-run-2` and leaves `asf/calc-run-1` untouched.
4. **Given** a target working branch name already exists unexpectedly for a brand-new run, **When** workspace creation checks branch ownership, **Then** it fails closed rather than overwriting the existing branch.

---

### User Story 3 - Local Test -> Push Working Branch -> CI Gate -> Local Merge & Push `targetBranch` (Priority: P1)

As an operator, I want the system to run `spec -> plan -> tasks -> implement -> test`, push the working branch to `origin` only after local tests pass, monitor the project's CI gate (including configured required checks, default 15-minute configurable timeout) on that exact pushed commit, and—only after CI passes—merge locally into `targetBranch` and push `targetBranch` to `origin` without opening a PR/MR, so that `targetBranch` only receives fully verified code.

**Why this priority**: Enforcing the strict order (`local test pass` -> `push working branch` -> `CI gate pass on pushed commit` -> `local merge into targetBranch` -> `push targetBranch`) ensures `targetBranch` on both local and remote is verified while preserving partial state safely on any failure.

**Independent Test**: Verify happy path reaches `COMPLETED` only after local tests, working-branch push, CI gate, local merge, and `targetBranch` push all pass; verify test failure, push failure, missing/failed/timed-out CI, target drift re-verification, conflict, dirty tree, and branch protection each fail closed with distinct statuses and zero force-pushes or auto-rollbacks.

**Acceptance Scenarios**:

1. **Given** `spec -> plan -> tasks -> implement -> test` completes with local tests passing, **When** the push step runs, **Then** the system pushes `asf/<task-slug>-<run-id>` to `origin` (never force-pushing) and records the exact pushed commit SHA `C`.
2. **Given** local tests fail, **When** the test/fix loop terminates in failure, **Then** the working branch is NOT pushed, CI is NOT awaited, and `targetBranch` is NOT merged.
3. **Given** pushing the working branch to `origin` fails (remote divergence, branch protection, or auth/network error), **When** the push step fails, **Then** the system stops with `PUSH_WORKING_BRANCH_FAILED`, does NOT force push, does NOT auto-rollback local commits, and does NOT merge into `targetBranch`.
4. **Given** commit `C` on the working branch was pushed to `origin`, **When** the system monitors the project's CI provider (`github` / `gitlab`) up to the configured timeout (default 15 minutes / 900s), **Then** every configured required CI check (or all checks/pipelines for commit `C` when no explicit list is configured, with at least one check/pipeline present and none still pending/in-progress) must complete and pass; if zero checks/pipelines exist, any check remains pending at timeout, any check fails, or remote/CI is unconfigured/unavailable, it stops with `CI_GATE_MISSING`, `CI_FAILED`, `CI_TIMEOUT`, or `INTEGRATION_UNAVAILABLE` without merging into `targetBranch` and without rolling back or deleting the pushed branch.
5. **Given** `targetBranch` advanced (locally or on `origin`) while waiting for CI, **When** the merge step prepares to integrate commit `C`, **Then** it updates the working branch by merging `targetBranch` into the working branch (preferring merge over rebase to avoid force-pushing), re-runs local tests, pushes the new commit, and re-verifies the CI gate before merging into `targetBranch`.
6. **Given** commit `C` passed CI, `targetBranch` has not drifted (or updated working branch passed re-test + re-CI), and `C` is still the exact CI-verified head of the working branch, **When** integration runs, **Then** the system merges commit `C` into local `targetBranch` and pushes `targetBranch` to `origin` without opening a PR/MR.
7. **Given** merging into local `targetBranch` encounters a conflict or dirty working tree, **When** local merge is attempted, **Then** it aborts cleanly (`MERGE_CONFLICT` or `DIRTY_WORKTREE`), leaves `targetBranch` and uncommitted user files untouched, and does not push.
8. **Given** local merge into `targetBranch` succeeded, **When** pushing `targetBranch` to `origin` fails (branch protection rejection or non-fast-forward remote divergence), **Then** the system does NOT force push, does NOT bypass branch protection, and does NOT auto-rollback or delete the local merge commit; it stops with `PUSH_TARGET_FAILED` (identifying `PROTECTED_BRANCH` or `REMOTE_DIVERGED`), states explicitly that local `targetBranch` holds the merged commit unpushed to `origin`, and provides operator recovery steps.
9. **Given** two runs target the same `targetBranch` concurrently, **When** they reach local merge and push, **Then** operations are serialized per repository/target branch so runs cannot interleave dirty states or overwrite each other's merge.

---

### User Story 4 - Post-Completion Teams Report (What / Why / How / Risk) (Priority: P2)

As an operator, I want the system to send a structured **What / Why / How / Risk** report to the configured Teams webhook/channel on both terminal success and failure outcomes (including outcome, branch names, commit SHA, and per-step statuses, with zero secrets or internal paths), and preserve completed merges with a warning if Teams delivery fails, so that stakeholders always receive an accurate, safe status report.

**Why this priority**: Operators need visibility into both passing and failing runs in Teams without risking secret leaks or rolling back already-merged work if Teams is temporarily unreachable.

**Independent Test**: Run both passing and failing workflows and verify Teams receives `What / Why / How / Risk` with branches, commit SHA, and step statuses (no secrets/internal paths); simulate Teams failure after a successful merge and verify the merge stays intact, `teamsReportStatus = FAILED` is recorded, and the run completes with warnings.

**Acceptance Scenarios**:

1. **Given** a run reaches any terminal outcome (success, blocked, or failure), **When** the Teams notification is dispatched to the configured Teams webhook/channel, **Then** the report includes `What / Why / How / Risk`, final outcome, working/`targetBranch` names, commit SHA, and step statuses (`test`, `push_working_branch`, `ci_gate`, `merge_target`, `push_target`), with all secrets and internal filesystem paths stripped/redacted.
2. **Given** both local merge into `targetBranch` and push of `targetBranch` to `origin` succeeded, **When** sending the Teams report fails, **Then** the system MUST NOT report Teams delivery as succeeded, MUST NOT rollback the merge or push, records `teamsReportStatus = FAILED`, and marks the run completed with warnings (`COMPLETED_WITH_WARNINGS`)—distinct from `PUSH_TARGET_FAILED`, where pushing `targetBranch` itself failed.

---

### Edge Cases

- **No Git repository / no remote / no CI configured**: Project lacks `.git`, `origin`, or CI configuration -> MUST NOT claim the push/CI/merge integration flow completed; fails closed (`INTEGRATION_UNAVAILABLE`) before merge.
- **Detached `HEAD`**: Branch list returns all local branches with `currentBranch = null`; UI requires explicit selection and never guesses `main`.
- **Deleted `baseRef` or `targetBranch`**: Selected branch disappears before workspace creation, resume, CI, or merge -> fail closed (`Git ref '<name>' does not exist in repository`), never falling back to `main` or `HEAD`.
- **Project switched while branches are loading**: Discard stale responses from previously selected project IDs.
- **Working branch changes during CI wait**: Only the exact commit SHA `C` that passed CI may be merged; newer unverified commits on the working branch MUST NOT be merged silently.
- **`targetBranch` changes during CI wait**: Merge `targetBranch` into the working branch (avoiding rebase/force-push), then re-run local tests, push, and re-verify CI before merging into `targetBranch`.
- **Merge conflict / dirty working tree**: Abort merge cleanly without touching uncommitted user edits; fail closed (`MERGE_CONFLICT` / `DIRTY_WORKTREE`).
- **Branch protection / remote divergence on `targetBranch` push**: Never force push, never bypass branch protection, never auto-open PR/MR, and never auto-rollback local merge; fail closed with `PUSH_TARGET_FAILED`, explicitly reporting that local `targetBranch` has the merged commit unpushed to `origin`.
- **Teams failure**: Never fake Teams success, never auto-rollback merge, never include secrets or raw local filesystem paths; on post-merge failure, mark `COMPLETED_WITH_WARNINGS` with `teamsReportStatus = FAILED`.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST provide `GET /projects/{project_id}/branches` returning existing local branches (`refs/heads/*`) and the currently checked-out branch (or `null` for detached `HEAD` / non-Git).
- **FR-002**: The dashboard New Task form MUST load branches into a `targetBranch` `<select>` on project change, default to the checked-out branch when present, and ignore stale responses when switching projects mid-request.
- **FR-003**: `POST /runs` MUST persist the selected branch as both `baseRef` and `targetBranch`, with zero fallback to `main`.
- **FR-004**: Workspace execution MUST create per-run working branches named `asf/<task-slug>-<run-id>` from `baseRef`; Resume MUST reuse the existing run's branch, Retry MUST allocate a new run ID and branch, and existing branches MUST NEVER be overwritten.
- **FR-005**: The workflow MUST execute `spec -> plan -> tasks -> implement -> test` on the working branch before any remote push or merge.
- **FR-006**: Only when local tests pass, the system MUST push `asf/<task-slug>-<run-id>` to `origin` without force-pushing, recording pushed commit SHA `C`.
- **FR-007**: Only after pushing the working branch succeeds, the system MUST monitor the project's CI provider (`github` / `gitlab`) for exact commit SHA `C` up to the configured timeout (default 15 minutes / 900s); at least one check/pipeline MUST exist, no check may still be pending/in-progress, and every configured required CI check (or all checks/pipelines for commit `C` when no explicit list is configured) MUST pass—empty checks, pending-at-timeout, missing checks, missing remote/CI, or CI failures MUST fail closed without merging.
- **FR-008**: If `targetBranch` changed while waiting for CI, the system MUST merge `targetBranch` into the working branch (avoiding force-push), re-run local tests, push, and re-verify CI before merging into `targetBranch`.
- **FR-009**: Only when CI passes for exact commit SHA `C` (and `targetBranch` has not unverified-drifted), the system MUST integrate that exact CI-verified commit `C` (excluding any unverified post-CI commits on the working branch) into local `targetBranch` (fast-forward to `C` or a merge commit whose merged working-branch parent is `C`) and push `targetBranch` to `origin` without auto-creating a PR/MR and without force-pushing, serializing concurrent runs targeting the same `targetBranch`.
- **FR-010**: Test failure, working-branch push failure, missing/pending/failed/timed-out CI, merge conflict, dirty working tree, target-branch push failure (including branch protection and remote divergence), and Teams delivery failure MUST each surface distinct statuses/error codes and actionable operator messages without force-pushes or automatic rollbacks/deletions.
- **FR-011**: On partial success where local merge into `targetBranch` succeeded but pushing `targetBranch` failed (`PUSH_TARGET_FAILED`), the system MUST NOT mark the run completed; it MUST report exact per-step state (explicitly noting local `targetBranch` has the merged commit unpushed to `origin`) and manual recovery guidance.
- **FR-012**: On both terminal success and terminal failure/blocked outcomes, the system MUST dispatch a Teams report (`What / Why / How / Risk`, outcome, branch names, commit SHA, and step statuses) to the configured Teams webhook/channel with zero secrets or internal paths; only when BOTH local merge and `targetBranch` push to `origin` succeeded and Teams delivery alone failed MUST the system record `teamsReportStatus = FAILED` and mark the run `COMPLETED_WITH_WARNINGS` without rolling back.

### Key Entities

- **Project Branch Summary**: Local branches (`refs/heads/*`), current checked-out branch (`null` if detached/non-Git), and Git availability flag.
- **Run Branch & CI State**: `baseRef`, `targetBranch`, `workingBranch` (`asf/<task-slug>-<run-id>`), `pushedCommitSha`, `ciVerifiedCommitSha`, `requiredCiChecks`, and `ciTimeoutSeconds` (default 900).
- **Step & Integration Statuses**: Distinct tracking for `test`, `push_working_branch`, `ci_gate`, `merge_target`, `push_target`, and `teams_report`.
- **Teams Summary Report**: Structured `What / Why / How / Risk` payload with outcome, branch names, commit SHA, and redacted step statuses.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of Git-backed projects load local branches into the New Task `targetBranch` selector with active branch pre-selected (or no default on detached `HEAD`), stale project-switch responses discarded, and 0 runs failing due to hardcoded `main`.
- **SC-002**: 100% of runs use `asf/<task-slug>-<run-id>` isolation (resumes reuse branch, retries allocate fresh branch, 0 overwritten branches) and execute `spec -> plan -> tasks -> implement -> test` -> push working branch -> CI gate -> local merge -> push `targetBranch`, with 0 merges when tests, push, or CI fail/timeout/missing.
- **SC-003**: 100% of integrations merge the exact CI-verified commit `C` from the working branch into `targetBranch` (either fast-forward to `C` or a merge commit whose merged working-branch parent is `C`, with 0 unverified post-CI working-branch commits included, and `targetBranch` drift handled by merging `targetBranch` into working branch and re-running test + CI), 0 auto-created PRs/MRs, 0 force-pushes, and 0 automatic rollbacks on partial failures.
- **SC-004**: 100% of terminal runs dispatch `What / Why / How / Risk` Teams reports containing branches, commit SHA, and step statuses with 0 leaked secrets or internal paths; `PUSH_TARGET_FAILED` (merge succeeded, push failed) remains a failed integration state, while post-merge+push Teams-only failures preserve both merge and push and mark `COMPLETED_WITH_WARNINGS`.

## Assumptions

- Local Git projects use `origin` as the remote for pushing both `asf/<task-slug>-<run-id>` and `targetBranch`.
- Branch protection on `targetBranch` is enforced by `origin` and respected fail-closed without bypassing or auto-creating PRs/MRs.
- Teams webhook/channel configuration is provided at the project or environment level.
