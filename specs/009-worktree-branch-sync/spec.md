# Feature Specification: Isolated Run Branches and Full-Run Remote Push

**Feature Branch**: `009-worktree-branch-sync`

**Created**: 2026-11-30

**Status**: Draft

**Input**: User description: "When assigning a task to a project, create an isolated branch, work on that branch across all task items, and push the complete passing result to the remote branch using the project's hosting credentials."

## Clarifications

### Session 2026-11-30

- Q: When a multi-item task run pushes to the remote branch, how should its passing checkpoints appear in the remote branch history? → A: Each passing task item is pushed as its own sequential commit in order on the remote branch (Option A).
- Q: How should the shared local and remote run branch be named, and what should happen if that exact branch name already exists on the remote host? → A: Use one shared deterministic name from task + run identifiers (Option A); allow fast-forward-only push on retry of the same run only when ownership is verified from the run's own recorded commit data (never by guessing the name), and fail safely (`failed`) without force-pushing if the branch belongs to another source or cannot be verified. A new run created by resuming from a failed run receives a new run identifier and therefore creates its own new branch (it never reuses the failed run's branch).
- Q: Within Feature 009, how should the CI check after pushing handle missing pipelines, cancelled/skipped (`UNKNOWN`) pipeline statuses, and commit-head matching? → A: Option C — match CI strictly to the pushed commit head, block (`blocked`) on cancelled/skipped (`UNKNOWN`) pipelines, and wait a short grace period (default 2 minutes, assumption) before concluding no CI exists; allowing no-CI runs to succeed is temporary for 009 only (no auto-merge) and MUST be changed to fail-closed in Feature 010.
- Q: Should failed/cancelled runs retain their local branch and working area for 7 days by default, and how should existing projects opt into isolated branch mode? → A: Option A — retain failed/cancelled local branches for 7 days from run completion (enforced across both end-of-run cleanup and startup/periodic pruning without requiring a restart, separate from direct-mode keep-changes-on-failure), and let existing projects opt into isolated branch mode via existing project settings.
- Q: When disallowed files (ignored, secret-bearing, or binary/oversized) appear in a run's changes before pushing, should they be excluded with a warning or fail the entire run? → A: Option A — validate all passing checkpoints before pushing any commit; exclude ignored and out-of-scope generated files with warnings listed in run details and change request Verification/Risk, and fail the entire run (`failed`, pushing nothing) if secret-bearing (using the existing secret scanner, distinguishing `.env` from `.env.example`/`.env.sample`), binary, or oversized files are present.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Isolated Branch Execution Across Project Types (Priority: P1)

When a developer assigns a task to a newly created git-backed project, the platform automatically isolates the run on its own dedicated branch and working area so the developer's primary local checkout and any uncommitted work in it remain untouched. Existing projects keep their configured behavior until updated, non-git local folders use direct editing with rollback protection, and remote-only projects submit change sets directly to the remote host.

**Why this priority**: Without branch isolation by default on new git projects, concurrent or failed runs can overwrite uncommitted developer edits in the primary checkout.

**Independent Test**: Register a new git-backed project with default settings, leave an uncommitted edit in the primary checkout, run a task, and verify the primary checkout is unchanged before, during, and after the run.

**Acceptance Scenarios**:

1. **Given** a newly created git-backed project with no explicit workspace-mode override and uncommitted changes in the developer's primary checkout, **When** a task run begins implementation, **Then** the system creates an isolated run branch and leaves the primary checkout and its uncommitted changes untouched.
2. **Given** an existing git-backed project created prior to this change, **When** a task run begins, **Then** its existing workspace configuration is preserved unless the user manually enables isolated branch mode.
3. **Given** a local project whose folder is not a version-controlled repository, **When** a task run begins, **Then** the system operates in direct mode with rollback protection on failure or cancellation.
4. **Given** a remote-only project with no local folder, **When** a task completes, **Then** the system submits the resulting change set directly to the remote hosting provider.
5. **Given** two concurrent runs started on the same git-backed project, **When** both execute implementation and testing, **Then** each run operates on its own isolated run branch and working area without affecting the other run or the developer's primary checkout.

---

### User Story 2 - Deterministic, Collision-Free Run Branch Naming (Priority: P1)

When a run pushes its completed work to the remote host, the remote branch name is deterministically derived from the task and run identifiers (including the unique run identifier), ensuring that repeated runs for the same task never collide or overwrite another run's remote history.

*Priority note*: Elevated to P1 alongside US1 because deterministic, collision-free branch naming is mandatory for safe concurrent runs and traceable remote pushes.

**Why this priority**: Predictable, run-scoped branch naming prevents silent overwrites across retries or concurrent runs and lets developers trace every remote branch back to its exact run.

**Independent Test**: Start two runs for the same task on a hosted project, push both, and verify each run creates a distinct remote branch derived from its task and run identifiers without colliding.

**Acceptance Scenarios**:

1. **Given** a task run executing on an isolated run branch, **When** the run pushes to the remote host, **Then** the remote branch name is deterministically derived from the task and run identifiers and recorded in the run details.
2. **Given** a remote branch with the same derived name already exists from a different run or external source, **When** the run attempts to push, **Then** the system fails safely with a clear conflict message, transitions the run to `failed`, and never force-pushes or overwrites existing history.

---

### User Story 3 - Push Complete Accumulated Passing Checkpoints Across All Task Items (Priority: P1)

When a task is broken into multiple sequential items, each item that passes review and testing is recorded as a distinct passing checkpoint on the run branch. When all items succeed, the remote push delivers every passing checkpoint in order—including file creations, modifications, deletions, and renames—rather than only the final item's changes.

**Why this priority**: Pushing only the final item's changes drops earlier items' work and produces broken change requests on the remote host.

**Independent Test**: Run a task with 3 items (including a file modification, a file deletion, and a file rename), pass review and tests for all 3, and verify the remote branch contains all 3 passing checkpoints in order.

**Acceptance Scenarios**:

1. **Given** a run with multiple task items where every item passes review and tests, **When** the run reaches the push step, **Then** all passing checkpoints from item 1 through item N are pushed to the remote branch in order.
2. **Given** a multi-item run where an item includes file deletions or renames and passes review and tests, **When** the run pushes to the remote host, **Then** those deletions and renames are accurately reflected on the remote branch.
3. **Given** a multi-item run where earlier items pass but any item fails review or tests without an operator skip, **When** the run stops, **Then** the system transitions to `failed`, pushes nothing to the remote host, and reports the blocking failure reason.
4. **Given** a run where all steps complete with zero net file changes across all items, **When** the run reaches the push step, **Then** the system does not push or open an empty change request and reports that there are no changes to push.

---

### Edge Cases

- What happens when the remote base branch advances while a run is in progress? The system detects the divergence before or during push, stops without pushing, retains the local run branch, and transitions the run to `failed` with a clear divergence reason.
- What happens when a remote push fails due to a transient network or hosting error? The run transitions to `failed` and the local run branch with its passing checkpoints is retained so the operator can trigger a retry without re-running implementation.
- What happens when an operator cancels a run before completion? Nothing is pushed to the remote host, the base branch remains untouched, the run transitions to `cancelled`, and the local run branch is cleaned up according to the 7-day retention policy.
- What happens when a project has no remote hosting configured? The run completes locally (`completed`) on its isolated run branch (or direct mode with rollback) without attempting a remote push.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST default newly created git-backed projects to isolated branch-per-run execution, while allowing users to explicitly select direct in-place editing.
- **FR-002**: System MUST preserve the existing workspace configuration of previously created projects and allow users to opt into isolated branch execution manually through the existing project settings (UI and API).
- **FR-003**: System MUST execute non-git local projects in direct mode with automatic rollback protection on failure or cancellation.
- **FR-004**: System MUST submit change sets for remote-only projects (projects without a local folder) directly to the remote hosting provider without requiring a local checkout.
- **FR-005**: System MUST keep the developer's primary local checkout (tracked files, untracked files, uncommitted edits, and active branch) completely untouched during isolated runs, including when multiple runs execute concurrently on the same project.
- **FR-006**: System MUST derive one shared local and remote branch name deterministically from the task and run identifiers (including the unique run identifier); if a branch with that name already exists on the remote host, the system MAY continue pushing via fast-forward only (never force-push) when the run's own recorded commit data proves the remote branch belongs to this same run (for retry), and MUST fail safely (`failed`) without overwriting if it belongs to another source or cannot be verified.
- **FR-007**: System MUST branch from the project's default base branch and MUST keep the base branch untouched until the change request is merged.
- **FR-008**: System MUST detect if the remote base branch diverged while the run was in progress; on divergence, the system MUST stop without pushing, retain the local run branch, transition the run to `failed`, and report the divergence reason.
- **FR-009**: System MUST record each task item that passes review and tests as a separate passing checkpoint on the run branch and push all passing checkpoints in order (including creations, modifications, deletions, and renames) only if every task item passes; if any item fails, nothing may be pushed and the run MUST transition to `failed`.
- **FR-010**: System MUST require all configured tests to pass—or be explicitly skipped by an operator—before pushing, and MUST record every operator test skip (operator, reason, and item) in the run details.
- **FR-011**: System MUST skip pushing and skip opening a change request when a run produces zero net file changes, reporting that no changes exist to push.
- **FR-012**: System MUST inspect all passing checkpoints before pushing any commit; it MUST exclude ignored files (matched by repository ignore rules) and out-of-scope generated files (files not belonging to any passing item's valid change set, such as test-run artifacts) from pushed changes, and MUST list every excluded file in both the run details and the change request description's verification and risk sections.
- **FR-013**: System MUST run the platform's existing secret detection across all passing checkpoints immediately before pushing any commit (distinguishing real environment secret files such as `.env` from non-secret template files such as `.env.example` or `.env.sample`); if secret-bearing, binary, or oversized files are present, the system MUST push nothing, fail the entire run (`failed`), and report a clear validation error.
- **FR-014**: System MUST resolve hosting credentials in priority order—per-project stored token first, then deployment environment fallback—MUST validate credential presence before starting a hosted run (failing early as `failed` if invalid), and MUST never expose tokens in logs, remote URLs, commits, or run details.
- **FR-015**: System MUST retain the local run branch when a remote push fails to allow retry (transitioning the run to `failed`), and for `failed` or `cancelled` runs without an open change request (including runs whose change request was closed without merging) MUST push nothing, record the run completion timestamp, and retain local run branches for a configurable retention policy (default: 7 days from run completion, configurable to immediate cleanup). Retention MUST apply uniformly to end-of-run cleanup, startup orphan cleanup, and ongoing periodic cleanup (expired branches are pruned without requiring a service restart), and does not conflict with direct-mode keep-changes-on-failure (which applies only to direct-mode runs).
- **FR-016**: System MUST record and display in the run details: the remote branch name, the last pushed commit identifier, and the opened change request link (when applicable).
- **FR-017**: System MUST match remote CI pipeline checks strictly to the run's pushed commit head, MUST transition to `blocked` on cancelled or skipped (`UNKNOWN`) pipeline statuses, and—if no pipeline appears immediately after push—MUST wait through a short grace period (default: 2 minutes) before concluding that no CI is configured (in 009 scope without auto-merge, no-CI runs may succeed).

### Unified Run States (Authoritative Reference for Features 009, 010, and 011)

**Run State** is the overall lifecycle state of a run, whereas **Merge Outcome** (defined in Feature 010) is the result of the merge step. Features 010 and 011 reference this table without redefining Run States:

| Run State | Definition & Resumability | Triggering Events | Corresponding Merge Outcome (Feature 010) |
| :--- | :--- | :--- | :--- |
| `completed` | Run finished all required steps successfully. | Local-only completion; hosted push completion (009 scope); or change request merged. | `merged automatically`, `merged manually` |
| `pending human merge` | Run is paused waiting for a human to merge an open change request; resumes to `completed` once merged. | Auto-merge disabled after CI pass (010). | `pending human merge` |
| `blocked` | Run is paused waiting on an external condition and **can resume** once that condition is resolved; change request stays open and source branch is kept. | CI failed, CI timed out, CI missing when disallowed, merge conflict, missing approval, branch protection, or insufficient merge permission (010). | `blocked` |
| `failed` | Run **terminated unsuccessfully** and cannot resume in place (a new retry/run is required). | Pre-flight credential/target-branch error; test failure without skip; remote base divergence*; remote push failure*; unredactable secret block; binary/oversized file rejection; or change request closed without merging. | `closed without merging` (or not applicable before merge) |
| `cancelled` | Run stopped by operator before completion; nothing pushed; local run branch follows 7-day retention policy. | Operator cancels the run. | Not applicable |

*\*Note*: For `remote push failure` and `remote base divergence`, the current run terminates as `failed`, while the local run branch is retained so the operator can inspect, rebase, or trigger a retry without losing passing checkpoints.

### Key Entities

- **Isolated Run Branch**: A per-run branch and working area derived deterministically from the task and run identifiers, storing sequential passing checkpoints.
- **Passing Checkpoint**: A verified snapshot of changes produced when a single task item passes both code review and tests.
- **Run Retention Policy**: Project/platform rule governing how long `failed` or `cancelled` run branches without an open change request (including `closed without merging`) are kept (default 7 days) before cleanup.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The developer's primary local checkout state (active branch, tracked files, and uncommitted/untracked files) is identical before and after any isolated run on a git-backed project.
- **SC-002**: For any multi-item run with N passing items, the pushed remote branch contains all N passing checkpoints in order, and any deleted or renamed files match the final passing state.
- **SC-003**: Two concurrent runs started on the same git-backed project execute on separate branches and complete without cross-run file contamination.
- **SC-004**: A run with missing or invalid hosting credentials fails during pre-flight validation before any implementation work begins, with zero token characters appearing in logs or run details.
- **SC-005**: Every completed hosted push displays the remote branch name, final commit identifier, and change request link in the run details.

## Out of Scope

- Per-project configurable target integration branch (such as `develop` vs `main`), remote CI pipeline gating rules, and automatic merging after CI passes (covered by Feature `010-target-branch-and-automerge`).
- Structured `What / Why / How / Risk` commit message formatting and developer completion reports (covered by Feature `011-commit-summary-what-why-how-risk`).

## Dependencies

- **Builds on**: Existing project profile management, per-project hosting token storage, review/test execution loop, and remote hosting adapters.
- **Prerequisite for**: `010-target-branch-and-automerge` (requires complete, deterministically named remote branches; Feature 010 MUST change 009's temporary "no CI succeeds" behavior to fail-closed/blocked by default before enabling auto-merge) and `011-commit-summary-what-why-how-risk` (adds structured commit and completion reporting on top of the push flow).

## Assumptions

- **Observed current behavior (verified against codebase; see `research.md` for module citations)**:
  - Newly created projects without an explicit workspace mode currently default to direct in-place editing, whereas existing profiles without the key default to automatic isolation for git-backed folders.
  - Local isolated runs currently use a run-scoped branch name, while remote pushes currently use a task-scoped branch name and submit only the final task item's change set rather than accumulated checkpoints across all items.
  - Non-git local folders currently use direct in-place mode with undo-journal rollback, and remote-only projects submit change sets directly to the remote host without a local checkout.
  - Failed and cancelled isolated runs currently remove their local branch and working directory immediately at run end, with orphan cleanup on startup.
- **Reasonable defaults chosen (assumptions)**:
  - Default retention period for `failed` and `cancelled` isolated branches without an open change request is 7 days (configurable down to immediate removal).
  - Default CI discovery grace period after pushing a new commit head is 2 minutes before concluding no CI is configured; allowing no-CI runs to succeed is temporary for 009 only (safe because 009 has no auto-merge) and must be tightened to fail-closed in Feature 010.
  - Maximum single-file size threshold and change-set file-count limit follow platform validation limits (assumption: default 1 MB per text file and 50 files per item change set; binary/NUL-byte content and oversized files fail validation).
  - Secret-file vs. template-file recognition (assumption): `.env` and `.env.*` files are treated as secret-bearing unless explicitly named as template/example files (`.env.example`, `.env.sample`, `.env.template`) that pass secret-content scanning.
  - Ignored and out-of-scope definitions: "ignored" means matched by the repository's own ignore rules; "out-of-scope generated" means files created or modified outside the passing items' valid change sets (such as build/test output).
  - Base branch for Feature 009 is the project's default branch; custom target branches are deferred to Feature 010.
