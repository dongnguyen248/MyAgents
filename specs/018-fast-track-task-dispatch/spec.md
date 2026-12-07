# Feature Specification: Fast-Track Task Dispatch & Direct-Branch Delivery

**Feature Branch**: `018-fast-track-task-dispatch`
**Created**: 2026-12-07
**Status**: Draft
**Input**: User description: "Fast-track small tasks directly to implement-test-push on target branch, separate delivery modes, and fix dispatch queue and branch handling"

## Clarifications

### Session 2026-12-07

- Q: Khi chạy chế độ `direct-push` mà test đã PASS và đã tạo commit local trên nhánh chính, nhưng lệnh `git push` lên remote bị lỗi, hệ thống nên xử lý commit local đó như thế nào? → A: Giữ nguyên commit local trên `targetBranch`, đánh dấu run `FAILED` kèm commit SHA và lý do lỗi push để người dùng tự xử lý (`pull --rebase` rồi push, hoặc revert), đồng thời gửi thông báo qua Teams để người quản lý quyết định.
- Q: Khi bắt đầu một run ở chế độ `direct-push`, nếu thư mục repo local đang sạch nhưng đang đứng ở nhánh khác với `targetBranch` đã chọn, hệ thống nên xử lý thế nào? → A: Từ chối chạy (fail-closed) với thông báo lỗi rõ ràng nêu rõ nhánh hiện tại và yêu cầu checkout đúng `targetBranch` trước (tuyệt đối không tự động `git checkout` chuyển nhánh).
- Q: Trong chế độ `quick` (task nhỏ vào thẳng implement), hệ thống nên xử lý bước `Code Review` bằng LLM như thế nào? → A: `quick` mặc định bỏ hẳn LLM Review (`implement → syntax/static/secret gate → test → delivery`); bổ sung thêm profile thứ 3 là `quick-review` (`implement → test → review`, tự động skip LLM review nếu test PASS và diff nhỏ).
- Q: Khi người dùng tạo task mới trên Dashboard và đổi `Workflow type` (`bug-fix`, `refactoring`, `feature-development`), form tạo task nên tự động gợi ý `Workflow profile` và `Delivery mode` như thế nào? → A: `bug-fix` tự động pre-select `Workflow profile = quick`, `refactoring` pre-select `quick-review`, `feature-development` pre-select `full` (người dùng luôn đổi lại được bằng 1 click); `Delivery mode` luôn theo mặc định an toàn của Project và chỉ bật `direct-push` khi project cấu hình mặc định hoặc người dùng tự chọn tay.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Fast-Track Execution for Small Tasks (Priority: P1)

As a project operator assigning a small, well-scoped task (such as a minor bug fix, small tweak, or isolated change), I want the task to skip the specification, planning, and task-breakdown stages and go straight into code implementation and automated testing, so that small changes finish quickly without wasting time or model budget generating multi-step planning documents.

**Why this priority**: Skipping unnecessary upfront planning stages for small tasks is the primary productivity and cost-efficiency gap requested by the user. It delivers immediate value on every small task even if used with existing branch workflows.

**Independent Test**: Submit a small task with the fast-track workflow profile selected and verify that the run starts directly at implementation, runs syntax/static/secret checks and automated tests (with bounded fix retries on test failure), never invokes specification, planning, or task-breakdown agents, and reaches completion cleanly.

**Acceptance Scenarios**:

1. **Given** a project with configured test commands, **When** an operator creates a task selecting the fast-track (`quick`) workflow profile, **Then** the run skips specification, planning, and task breakdown completely (zero planning LLM calls) and enters implementation immediately using the task title and requirement.
2. **Given** a fast-track run whose implementation passes syntax, static, secret-scan, and test checks, **When** the test stage passes, **Then** the run advances directly to delivery/completion without waiting for manual document approvals.
3. **Given** a fast-track run whose tests fail on the first attempt, **When** the failure is a code defect within the configured fix budget, **Then** the run enters the bounded fix loop and re-tests automatically until tests pass or the fix budget is exhausted (escalating cleanly on exhaustion).
4. **Given** an operator creating a standard or complex task, **When** the full workflow profile is selected (the default for unconfigured or large tasks), **Then** the existing multi-stage workflow (`spec -> plan -> task -> implement -> review -> test -> delivery`) runs identically to previous behavior.

---

### User Story 2 - Direct-to-Target-Branch Delivery Without Creating a New Branch (Priority: P1)

As a project operator running a small task on a repository I control, I want the option to execute the task directly on the chosen target branch (for example, the main branch) without creating a separate feature branch or pull request, so that once automated tests pass, the verified changes are committed and pushed straight to the target branch.

**Why this priority**: Creating feature branches and waiting on pull-request merges adds heavy friction for small solo or trusted-repo tasks. Direct-branch commit-and-push completes the end-to-end "implement -> test -> push" loop requested by the user.

**Independent Test**: Configure or submit a task with direct-push delivery on a local repository with a configured remote and clean target branch; verify that no feature branch is created, only the task's modified files are staged and committed after tests pass, the commit is pushed to the target branch and verified on the remote, and any failed/cancelled run leaves the target branch completely clean.

**Acceptance Scenarios**:

1. **Given** a repository checked out on the selected target branch with a clean working tree and aligned with its remote, **When** a task using direct-push delivery passes all pre-commit safety checks and automated tests, **Then** the system stages only the files modified/created/deleted by the task, creates a single clean commit on the target branch, pushes to the remote target branch without force-pushing, verifies the remote commit matches the local commit, and marks the run completed.
2. **Given** a task using direct-push delivery, **When** tests fail and exhaust the fix budget, or an operator cancels the run, **Then** all changes made by the task are reverted so the target branch working tree returns to its original clean state and nothing is committed or pushed.
3. **Given** a repository with uncommitted developer changes on the target branch or a remote target branch that has advanced ahead of local, **When** a direct-push run starts or attempts to push, **Then** the system fails closed with a clear diagnostic error and does not overwrite local work or force-push.
4. **Given** a remote target branch protected by branch-protection rules, **When** the direct push is rejected by the remote, **Then** the system reports a clear protected-branch failure without attempting any bypass or force-push.

---

### User Story 3 - Mutually Exclusive Delivery Modes & Consistent Branch Tracking (Priority: P1)

As a project operator using pull-request, merge-target, or direct-push workflows, I want each run to follow exactly one unambiguous delivery strategy and track the exact branch it pushed to, so that runs never fail due to conflicting delivery steps or mismatched branch names between CI and merge stages.

**Why this priority**: Existing runs suffer from branch-name mismatches between pipeline execution and merge polling, as well as conflicting post-test merge steps running after a pull request was already merged. Fixing this ensures all three delivery modes work reliably without interfering with each other.

**Independent Test**: Run one task in each delivery mode (`pull-request`, `merge-target`, `direct-push`) and verify that: (a) `pull-request` pushes to the run's branch, polls the same branch's change request, and completes without triggering a duplicate local merge/push; (b) `merge-target` verifies CI on the feature branch, merges into the target branch locally, and pushes; (c) `direct-push` skips pull-request/merge-polling stages entirely.

**Acceptance Scenarios**:

1. **Given** a run configured for `pull-request` delivery, **When** the CI stage pushes to the run's working branch and opens a change request, **Then** the merge-awaiting stage queries that exact same working branch (including any run identifier suffix) and, once merged, marks the run completed without executing a second local merge-and-push cycle.
2. **Given** a run configured for `merge-target` delivery, **When** local tests pass on the isolated feature branch, **Then** the system pushes the feature branch, verifies CI, syncs/merges into the target branch, pushes the target branch, and completes without opening or waiting on a manual pull request.
3. **Given** a run configured for `direct-push` delivery, **When** local tests pass on the target branch, **Then** the system commits and pushes directly to the target branch without invoking feature-branch creation, pull-request creation, or merge polling.

---

### User Story 4 - Safe Direct-Mode Concurrency & Priority-Aware Dispatch Queue (Priority: P2)

As an operator submitting multiple tasks (individually or in a batch) with different priorities, I want urgent tasks to be dispatched ahead of lower-priority queued tasks, and I want the system to prevent two direct-workspace runs from modifying the same project directory simultaneously.

**Why this priority**: Allowing direct-branch work without per-project serialization risks corrupting the working tree and mixing commits across concurrent tasks. Meanwhile, honoring task priority makes the existing priority selector truthful and operationally useful.

**Independent Test**: Submit a batch of tasks with mixed priorities (`LOW`, `HIGH`, `CRITICAL`) on a capacity-constrained queue and verify dispatch order respects priority within each lane. Submit two direct-mode runs for the same project concurrently and verify the second waits in queue until the first reaches a terminal state, while a direct-mode run for a different project can still proceed in parallel.

**Acceptance Scenarios**:

1. **Given** multiple new tasks waiting for a drive slot in the same queue lane, **When** a slot becomes available, **Then** the queue dispatches the highest-priority ready task first (`CRITICAL` > `HIGH` > `MEDIUM` > `LOW`), breaking ties by registration order (FIFO).
2. **Given** an active run operating directly on a project's working directory (direct workspace or direct-push mode), **When** another run for the same project enters the queue, **Then** the second run remains queued (showing that it is waiting for the project's workspace) until the first run completes, fails, or is cancelled.
3. **Given** an active direct-mode run on Project A and a queued run on Project B with an available global concurrency slot, **When** the scheduler claims the next ready run, **Then** Project B's run starts immediately without being blocked by Project A.

---

### User Story 5 - Tiered Task Classification & Optional Test-First Lightweight Review (Priority: P3)

As an operator creating tasks on the dashboard, I want clear guidance and controls to choose between Quick (small task), Full (standard multi-step feature), and Automatic Split (oversized requirement), and an option to run automated tests before code review on lightweight tasks so redundant review calls can be skipped when tests pass on small diffs.

**Why this priority**: Ties together task sizing, the existing requirement splitter, and the existing review skip optimization into a cohesive, transparent user experience without adding cognitive overhead.

**Independent Test**: Enter a short requirement in the task creation form and verify the UI surfaces the recommended quick profile with one-click override to full; enter a long requirement and verify full/split indication. Run a lightweight-review task whose tests pass on a small diff and verify the review step records a skipped-pass outcome with zero review LLM calls.

**Acceptance Scenarios**:

1. **Given** an operator entering a task requirement, **When** they choose a workflow profile (`quick`, `quick-review`, or `full`) and delivery mode (`direct-push`, `merge-target`, or `pull-request`), **Then** the submitted task carries those explicit selections to the backend and executes the chosen pipeline.
2. **Given** a task using the existing workflow type selector (`bug-fix`, `refactoring`, `feature-development`), **When** the operator does not override the workflow profile manually, **Then** the system applies a sensible default profile (or clearly displays the active workflow profile) rather than silently ignoring the selection.
3. **Given** a task configured with test-before-review lightweight mode whose diff is within the small-diff threshold and whose tests pass, **When** the review stage runs after tests, **Then** the review stage automatically approves without making an LLM call and records the skip reason in the run audit trail.

---

### Edge Cases

- **Uncommitted developer files in direct-push mode**: If the target repository has untracked or modified developer files when a direct-push run starts, the run MUST fail closed at pre-flight (before editing any files) rather than risking accidental commit or revert of developer work.
- **Unstaged/untracked files created during test execution**: Build artifacts or temporary test caches (e.g., bytecode, coverage files) created during test runs MUST NOT be committed when committing a direct-push task; only the explicit file paths produced by the task's change set may be staged.
- **Secret detected in generated code**: Even in `quick` + `direct-push` mode, secret scanning MUST run before any commit or push; if a secret is detected, the commit/push is blocked and the run fails closed.
- **Remote target branch moved during test execution or push rejected**: If `git push` fails after tests pass and the local commit is created (e.g., `origin/<targetBranch>` diverged mid-run or branch protection rejected the push), the system MUST NOT force-push or discard the local commit; it MUST retain the local commit on `targetBranch`, mark the run `FAILED` with the local commit SHA and failure reason, and dispatch a terminal Teams notification (when configured) so the manager/operator can decide whether to `pull --rebase` and push or revert.
- **No remote configured for a local-only Git project**: In `direct-push` mode, if the repository has no `origin` remote configured, the system MUST fail closed with a clear configuration error (or only allow local-only commit if explicitly configured; default is fail closed because push was requested).
- **Direct-push on a non-Git folder**: If an operator selects `direct-push` on a project whose local folder is not a Git repository, validation MUST reject the combination up front with a clear error message.
- **Historical runs and resume compatibility**: Existing in-flight, paused, or failed runs created before this feature MUST continue to load, display, and resume using their recorded workflow definition and delivery behavior without breaking.
- **Empty change set (no-op implementation)**: If implementation produces zero file changes in `direct-push` mode, the run MUST NOT attempt an empty commit or push and must fail or report cleanly as a no-op.
- **Task split interaction**: Oversized requirements that trigger automatic splitting MUST always use the full workflow per child part (or require explicit confirmation) and MUST NOT silently direct-push partial unreviewed chunks to a main branch unless explicitly configured.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST support three explicit workflow execution profiles per task:
  - `full`: existing multi-stage pipeline (`spec -> plan -> task -> implement -> review -> test -> delivery`).
  - `quick`: fast-track pipeline (`implement -> test -> delivery` with bounded fix loop), skipping specification, planning, task breakdown, and LLM code review completely.
  - `quick-review`: lightweight pipeline (`implement -> test -> review -> delivery` with bounded fix loop), skipping specification, planning, and task breakdown while running tests before review so small passing diffs skip the LLM review call automatically.
- **FR-002**: In `quick` mode, the system MUST NOT invoke specification, planning, or task-breakdown agents (zero LLM calls for those stages) and MUST start execution directly at code implementation using the task's title and requirement.
- **FR-003**: In `quick` mode, the system MUST still enforce all code-safety and quality gates before delivery: path allowlist/denylist validation, syntax validation, static analysis gate (when configured), secret scanning, and automated test execution.
- **FR-004**: In `quick` mode, if automated tests fail due to code defects, the system MUST route through the existing bounded fix loop (respecting configured fix limits and escalation rules for environment failures, test timeouts, and no-tests conditions).
- **FR-005**: System MUST support three explicit, mutually exclusive delivery modes per run (with project-level default and per-task override):
  - `pull-request`: isolated feature branch → push & open change request → await merge.
  - `merge-target`: isolated feature branch → push & verify CI → sync/merge into target branch → push target branch.
  - `direct-push`: work directly on the selected target branch without creating a feature branch → after tests pass, commit only task-modified files and push directly to the remote target branch.
- **FR-006**: System MUST validate delivery mode compatibility before starting a run (e.g., reject `direct-push` on non-Git projects or when no target branch is specified).
- **FR-007**: In `direct-push` mode, before modifying any files, the system MUST verify that the repository is already checked out on the selected target branch (refusing to switch branches automatically; failing closed with the current branch name if mismatched), has a clean working tree, has a configured remote, and is not behind the remote target branch; any check failure MUST fail closed before edits occur.
- **FR-008**: In `direct-push` mode, upon test pass, the system MUST stage exclusively the file paths changed by the task (never broad wildcard staging), scan for secrets, commit with a descriptive Conventional Commit message, push without force flags, and verify that the remote branch head matches the pushed commit. If the push fails after the local commit is created (e.g., diverged remote or protected branch), the system MUST retain the local commit on `targetBranch`, mark the run `FAILED` with the local commit SHA and redacted failure reason, and send a terminal Teams notification (when configured) so the manager/operator can decide the next action.
- **FR-009**: In `direct-push` mode, if the run fails, escalates to failure, or is cancelled **before a local commit is created**, the system MUST revert all file changes written by the run so the target branch working tree remains clean.
- **FR-010**: In `pull-request` delivery mode, the merge-awaiting stage MUST look up the change request using the exact working branch name pushed by the pipeline stage, and completing the merge stage MUST NOT trigger a second local merge-and-push integration pass.
- **FR-011**: System MUST serialize runs that operate directly on a project's working directory (both `direct` workspace mode and `direct-push` delivery mode) so at most one such run is active per project at any time, while still allowing runs on different projects or isolated worktrees to execute concurrently up to the global concurrency limit.
- **FR-012**: The task dispatch queue MUST order waiting runs within each lane (`resume` before `new`) by task priority (`CRITICAL` > `HIGH` > `MEDIUM` > `LOW`), breaking ties by registration sequence (FIFO).
- **FR-013**: The task creation interface MUST allow operators to select the workflow profile (`quick`, `quick-review`, `full`) and delivery mode (`direct-push`, `merge-target`, `pull-request`), defaulting delivery mode to the project's configured default (never auto-enabling `direct-push` solely from workflow type) and displaying a clear safety indicator whenever `direct-push` is selected on a target branch.
- **FR-014**: Changing the workflow type selector on the task creation interface MUST pre-select the corresponding default workflow profile (`bug-fix` → `quick`, `refactoring` → `quick-review`, `feature-development` → `full`) while allowing one-click manual override by the operator.
- **FR-015**: In the `quick-review` profile, automated tests MUST execute before code review so that small passing changes automatically invoke the existing zero-LLM-call review fast-path and record the skip reason, while larger diffs still receive LLM review before delivery.
- **FR-016**: System MUST preserve full backward compatibility with existing stored runs, project profiles, and API payloads: omitting new fields (`workflowProfile`, `deliveryMode`) MUST default to existing safe behavior so historical runs load and resume without error.
- **FR-017**: System MUST record measurable telemetry for every run, including selected `workflowProfile`, `deliveryMode`, total LLM calls, total wall-clock duration, and whether review/planning stages were bypassed, enabling before/after efficiency comparison.
- **FR-018**: All error messages, commit details, and activity logs produced by direct-push, branch tracking, and queue gating MUST pass through secret redaction and MUST NOT expose credentials, tokens, or raw sensitive environment data.

### Key Entities

- **Workflow Profile**: A named execution template controlling which stages a task traverses (`full`, `quick`, or `quick-review`), independent of the project's identity.
- **Delivery Mode**: A mutually exclusive strategy defining how verified code changes leave the workspace (`pull-request`, `merge-target`, or `direct-push`).
- **Task Dispatch Entry**: A queued run record carrying its lane (`resume` or `new`), priority rank (`CRITICAL`, `HIGH`, `MEDIUM`, `LOW`), project workspace exclusivity requirement, and registration sequence.
- **Direct-Push Integration Result**: The auditable outcome of a direct-branch delivery, recording target branch, staged file list, commit identifier, remote push verification status, and any failure code (e.g., dirty tree, diverged remote, protected branch).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Small tasks executed in `quick` mode make **0 LLM calls** for specification, planning, and task breakdown (100% reduction in upfront planning LLM calls compared to `full` mode).
- **SC-002**: End-to-end time from task submission to passing-test push for a small 1-file change in `quick` + `direct-push` mode is reduced by at least **50%** compared to running the same task through the `full` workflow with feature-branch PR flow.
- **SC-003**: **100%** of `direct-push` runs create zero temporary feature branches in the repository and stage only files belonging to the task's verified change set (0 unrelated files committed).
- **SC-004**: **100%** of failed or cancelled `direct-push` runs leave the target branch working tree clean with zero uncommitted task changes remaining.
- **SC-005**: **0** branch-mismatch errors between CI push and merge polling in `pull-request` mode, and **0** duplicate post-merge push/CI failures across all three delivery modes.
- **SC-006**: Under concurrent load, **0** overlapping direct-workspace runs execute simultaneously on the same project, and **100%** of queued runs in the same lane dispatch in strict priority order (`CRITICAL` > `HIGH` > `MEDIUM` > `LOW`).
- **SC-007**: **100%** of existing stored runs and project profiles without the new fields continue to load, run, and resume with zero breaking changes.

## Assumptions

- **Default safety**: When `workflowProfile` or `deliveryMode` is not specified by a caller or project profile, the system defaults to the existing full workflow and isolated branch delivery (backward-compatible and fail-safe).
- **Single-item scope for `quick` mode**: A `quick` task is treated as a single atomic implementation item (no multi-item task dependency graph). Tasks requiring multi-step decomposition should use `full` or automatic splitting.
- **Target branch opt-in**: Direct-push to a target branch is an explicit opt-in per project or per task; projects with remote branch protection on `main`/`master` will naturally fail closed with a clear error if direct-push is attempted there.
- **Local Git credentials**: Direct-push relies on the same Git remote authentication already configured for the project's local repository (just like existing target-branch push), without introducing new secret storage mechanisms.
- **Scope boundary**: Automatic conflict resolution (e.g., AI-driven git rebase/merge conflict solving when `origin/<targetBranch>` diverges mid-run) is out of scope for v1; diverged remotes fail closed cleanly for operator action.
