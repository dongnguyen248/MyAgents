# Research: Fast-Track Task Dispatch & Direct-Branch Delivery

**Feature**: `018-fast-track-task-dispatch`
**Date**: 2026-12-07

## 1. Multi-Workflow Orchestration Without Breaking `Orchestrator` or `resume_compat`

- **Decision**: Introduce a lightweight `WorkflowCatalog` collaborator (`src/asf/orchestrator/workflow_catalog.py`) owned by `Orchestrator`, holding a mapping of `workflow_id -> (WorkflowDefinition, StageGraph)`. `Orchestrator.__init__` keeps its existing `definition` parameter as the default (`software-development`) and accepts an optional `extra_definitions: Sequence[WorkflowDefinition] | None = None`. Every per-run operation resolves `(definition, graph)` via `catalog.for_run(run)` using `run.definition["id"]`.
- **Rationale**:
  - Preserves 100% backward compatibility with all existing unit/integration tests and stored runs in MariaDB (`run.definition` already stores the full contract including `id`).
  - Avoids bloating `Orchestrator` (already near class/file limits per Constitution Principle I) by extracting catalog lookup and graph construction into a small, focused collaborator.
  - Keeps `resume_compat.py` intact: resuming a failed `quick`, `quick-review`, or `full` run compares against the matching catalog entry for that workflow ID.
- **Alternatives considered**:
  - *Single workflow with dynamic step-skipping flags inside `engine.py`*: Rejected because `StageGraph` is statically compiled from `WorkflowDefinition`; dynamic skipping would require ad-hoc transition bypasses in `engine.py` and complicate `resume_compat` and UI stepper rendering.
  - *Multiple `Orchestrator` instances per profile*: Rejected because `FactoryService`, `RunStore`, `RunQueue`, and `ApprovalService` assume a single `Orchestrator` facade.

## 2. Supporting `quick` (No Review) and `quick-review` (Test-Before-Review) in `code_loop.py`

- **Decision**: Generalize `code_steps()` and `loop_graph()` in `src/asf/orchestrator/code_loop.py` to support three valid code-loop shapes:
  1. `implement -> review -> test` (existing `full` workflow): `CODE_FIX --COMPLETE--> review`.
  2. `implement -> test` (`quick` workflow, no `review` step): `CODE_FIX --COMPLETE--> test`.
  3. `implement -> test -> review` (`quick-review` workflow, test-before-review): `CODE_FIX --COMPLETE--> test` so `review` always receives a fresh passing `TEST_REPORT` and triggers `ReviewAgent._skipped_review` when the diff is within `max_diff_lines`.
- **Rationale**:
  - `ReviewAgent._skipped_review` (`src/asf/agents/review/agent.py:156`) already implements the exact zero-LLM-call fast path when a passing `TEST_REPORT` for the current `CODE` version is attached. Running `test` before `review` in `quick-review` unlocks this capability on the first pass with zero changes to `ReviewAgent`'s review logic.
  - `quick` drops `review` from its workflow definition completely, guaranteeing 0 review LLM calls while preserving `prepare_code_publication` (syntax gate), `run_pre_review_static_gate` (static gate), and `TestAgent` + `CODE_FIX` loop.
- **Alternatives considered**:
  - *Keeping `review` in `quick` and force-skipping it via a flag*: Rejected because it still creates a `CODE_REVIEW` stage in the UI stepper and adds unnecessary state transitions.

## 3. Zero-LLM-Call Synthetic Artifacts for `quick` and `quick-review`

- **Decision**: Create `src/asf/orchestrator/fast_track.py` to deterministically synthesize lightweight `SPEC`, `PLAN`, and single-item `TASK` (`T-1`) artifacts at `start_execution` time when `workflowProfile` is `quick` or `quick-review`. Pre-populate `run.artifacts` and `run.artifact_history` so `ImplementAgent`, `FixAgent`, `TestAgent`, and `ReviewAgent` receive valid, traceable artifacts with 0 LLM calls. In `ImplementAgent` and `FixAgent`, permit an empty `expectedFiles` list when `workflowProfile in ("quick", "quick-review")` so the agent relies on `repo_map` to identify target files.
- **Rationale**:
  - Preserves the single-shot contracted agent model (Constitution Principle VII) and all artifact traceability/provenance invariants across `implement`, `fix`, `review`, `test`, and the dashboard Artifacts viewer.
  - Guarantees 0 planning LLM calls (SC-001) and deterministic-first execution (Constitution Principle VI).
  - Avoids rewriting prompt templates and validation contracts across 4 separate agents simultaneously.
- **Alternatives considered**:
  - *Making `SPEC`/`PLAN`/`TASK` optional in all 4 agents and rewriting every prompt builder*: Rejected as high blast radius with risk of breaking golden prompt tests (`tests/golden/`).

## 4. Mutually Exclusive Delivery Modes & Fixing Hosting Branch/Merge Conflicts

- **Decision**: Introduce an explicit `deliveryMode` (`pull-request` | `merge-target` | `direct-push`) with canonical constants in `src/asf/common/constants/workflow.py`:
  - Fix the existing bug in `src/asf/integrations/hosting/actions.py:124` where `await_merge` used `branch_for_task(request.task_id)` instead of `_branch_name(request)`.
  - Enforce mutual exclusivity in `maybe_run_post_test_integration` (`src/asf/orchestrator/ci_push_state.py`):
    - `pull-request`: `run-pipeline` + `await-merge` own delivery; `maybe_run_post_test_integration` is a no-op (prevents duplicate push/merge/diverged errors after PR merge).
    - `merge-target`: `maybe_run_post_test_integration` runs `push_working_branch -> CI gate -> target drift sync -> merge_and_push_target` (existing local merge flow); `ci`/`merge` hosting steps are bypassed or omitted.
    - `direct-push`: `maybe_run_post_test_integration` invokes `direct_commit_and_push` in a new focused module `src/asf/tools/direct_push.py`.
  - Default resolution for backward compatibility (FR-016): if `deliveryMode` is omitted, a run with `targetBranch` and a workflow containing `ci`/`merge` steps with a configured hosting provider defaults to `pull-request` (or `merge-target` when no `ci`/`merge` steps exist, preserving existing test expectations).
- **Rationale**:
  - Resolves both the branch-mismatch bug and the post-merge collision cleanly.
  - Keeps `branch_integration.py` (currently 411 lines) well below the 500-line file limit by placing direct-push logic in `src/asf/tools/direct_push.py`.
- **Alternatives considered**:
  - *Overloading `workspaceMode: direct` to mean `direct-push`*: Rejected because `workspaceMode: direct` also serves non-Git local folders and local-only edits without pushing. Separating `deliveryMode` keeps workspace isolation orthogonal to Git delivery.

## 5. Direct-Push Safety, Staging, Failure Handling & Teams Notification

- **Decision**: Implement `src/asf/tools/direct_push.py` with strict fail-closed guards:
  1. **Pre-flight** (before any file edits): verify `repo_path` is a Git repo, `HEAD` is already on `targetBranch` (never auto-checkout; fail closed with current branch name per Clarification Q2), `git status --porcelain` is empty, `origin` remote exists, and `refs/heads/<targetBranch>` is not behind `refs/remotes/origin/<targetBranch>`.
  2. **Per-run direct binding**: For `direct-push` runs, `LocalWorkspace` runs in direct mode with `RunJournal` tracking every written file, and `run.branch_name` is set to `None` (no `asf/...` feature branch created).
  3. **Commit & push after tests PASS**:
     - Extract exact relative file paths from the verified `CODE` ChangeSet(s); reject empty ChangeSet.
     - Validate all paths via `validate_relative_path` / `check_denied_paths` and scan content via `scan_secrets`.
     - Run `git add -- <paths>` (never `git add -A`), `git commit -m "<conventional message>"`, `git push origin refs/heads/<targetBranch>:refs/heads/<targetBranch>` (no `--force`), and `_verify_pushed_sha`.
  4. **Failure handling** (per Clarification Q1):
     - Failure/cancellation *before* commit → `RunJournal.revert()` restores clean working tree.
     - `git push` failure *after* local commit → keep local commit on `targetBranch`, record `localCommitSha` + `directPush: FAILED` in `run.integration_steps`, mark run `FAILED` with redacted reason + manual recovery guidance (`git pull --rebase && git push` or `git reset HEAD~1`), and ensure `send_terminal_teams_report` fires with commit SHA and reason.
- **Rationale**: Satisfies Constitution Principle II (fail-closed, secret scan, redaction), Principle IV (never `git add -A`, never force-push), and Clarifications Q1 & Q2.

## 6. Per-Project Direct-Mode Serialization & Priority-Aware `RunQueue`

- **Decision**:
  - Add `priority: str = "MEDIUM"` to `Admission` and `QueueEntry` in `src/asf/api/service/queue.py`.
  - Update `QueueEntry.sort_key` to `(lane_rank, priority_rank, sequence)` where `PRIORITY_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}` (defined in `src/asf/common/constants/workflow.py`).
  - Add `exclusive_project: bool = False` to `Admission` / `QueueEntry` (true when project's effective workspace mode is `direct` OR the run's `deliveryMode == "direct-push"`).
  - In `QueueMixin._claim_locked`, pass a `ready` predicate to `self._queue.pop_ready(ready=...)` that rejects any entry whose `exclusive_project` is true and whose `project_id` already has an active run in `self._drive_active` (or any non-terminal direct-mode run actively holding that project's working tree).
- **Rationale**: Guarantees 0 overlapping direct-workspace edits on the same project while allowing full parallelism across different projects or worktree-mode runs (SC-006).
