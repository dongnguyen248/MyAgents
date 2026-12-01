# Tasks: Isolated Run Branches and Full-Run Remote Push (`009-worktree-branch-sync`)

**Input**: Design documents from `specs/009-worktree-branch-sync/` (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/hosting-and-run-contract.md`)  
**Rule**: Test-first per phase (write failing tests before implementation). Every task touches a single layer (`<=4` files). System remains runnable after every phase.  
**Baseline Ratchet Rule**: For every task touching a file in `.code-structure-baseline.json` (`engine.py`, `actions.py`, `worktree.py`, `local.py`, `demo.py`, `graph.py`), new logic MUST live in a **new small module** (`git_push.py`, `ci_gate.py`, `pre_push_check.py`, `ci_escalation.py`, `worktree_retention.py`, `retention_loop.py`); the baseline file only adds a thin call site and MUST NOT increase in line count or complexity (extract helpers if touching a baselined function such as `run_pipeline`, `build_hosting_actions`, `ensure`, `sweep`, or `Orchestrator.__init__`).  
**Definition of Done (Every Task)**: `ruff check src tests harness`, `ruff format --check src tests harness`, `mypy src`, `bandit -c .bandit -r src -q`, `pytest -q`, and `python scripts/check_code_structure.py --baseline .code-structure-baseline.json` (plus `npm run build && npm test && npm run lint` in `apps/dashboard` for UI tasks) MUST all pass with real command output recorded.

---

## Phase 1 (P1): Independent Low-Risk Fixes (Askpass + Pre-Flight Credentials, SHA CI, `CI_ESCALATED` + 2-Min Grace, Token Hardening)

- [x] **T001** [P] Write failing unit tests for hardened token file permissions (`0o600` / Windows user ACL) and non-leakage in `tests/unit/test_hosting_tokens.py` | **Covers**: `FR-014`, `SC-004` | **Deps**: none (commit `8e0968c`)
- [x] **T002** [P] Write failing unit tests for Windows `.cmd` / POSIX `.sh` `GIT_ASKPASS` helper (token only via `ASF_GIT_ASKPASS_TOKEN` env, absent from script/argv/logs/URL), fail-closed self-signed TLS, `verify_access()` (REST + `git push --dry-run`), and SHA-filtered `pipeline_status(commit_sha=...)` in `tests/unit/test_git_push.py`, `tests/unit/test_hosting_gitlab.py`, and `tests/unit/test_hosting_github.py` | **Covers**: `FR-014`, `FR-017` | **Deps**: none
- [x] **T003a** [P] Write failing unit tests for `CI_ESCALATED` state-machine wiring (`PIPELINE_UNKNOWN` -> `CI_ESCALATED`, `Trigger.RESUME` -> `ci`, `Trigger.CANCEL` -> `CANCELLED`, `approve_escalated_run` rejection on `CI_ESCALATED`, `resume_escalated_run` when `agent_id is None`, and `now_activity` / `review_state` waiting reason + `suggestedActions`) in `tests/unit/test_ci_escalation.py` and `tests/unit/test_escalation_ops_ci.py` | **Covers**: `FR-017` | **Deps**: none
- [x] **T003b** [P] Write failing unit tests for pre-flight credential failure before `spec`/`implement` dispatch (`SC-004`), 2-minute CI grace (`PIPELINE_PENDING_CREATION`), `PIPELINE_UNKNOWN` from hosting actions, CI error-code routing (`PIPELINE_FAILED`, `PIPELINE_RUNNING` exhaustion, `HOSTING_CONFIG`, `HOSTING_ERROR`), and zero token characters across logs/run details/commit messages/URLs in `tests/unit/test_hosting_actions.py`, `tests/unit/test_ci_gate.py`, and `tests/unit/test_preflight.py` | **Covers**: `FR-014`, `FR-017`, `SC-004` | **Deps**: none
- [x] **T004** [P] Harden `hosting_tokens.json` permissions (`0o600` POSIX / user-only ACL Windows) in `src/asf/api/hosting_tokens.py` | **Covers**: `FR-014` | **Deps**: `T001` (commit `93be6d3`)
- [x] **T005** Implement `GIT_ASKPASS` (`.cmd`/`.sh` reading `ASF_GIT_ASKPASS_TOKEN`), `git push --dry-run` helper, `redact_text` scrubbing, and fail-closed TLS handling in new module `src/asf/integrations/hosting/git_push.py` (`ports.py` Protocol extension moved to `T007`) | **Covers**: `FR-014`, `FR-017` | **Deps**: `T002` (commit `e9449b0`)
- [x] **T006** Run and verify `bandit -c .bandit -r src -q` on new `subprocess`/`GIT_ASKPASS`/temp-file code in `src/asf/integrations/hosting/git_push.py` (confirming `shell=False`, safe `tempfile` usage without hardcoded `/tmp` `B108`, no hardcoded secrets `B105`/`B106`, no `sslVerify=False` `B501`, and zero unapproved `# nosec` suppressions) | **Covers**: `FR-014` | **Deps**: `T005`
- [x] **T007** Extend `src/asf/integrations/hosting/ports.py` (`verify_access`, `remote_branch_head`, `pipeline_status(commit_sha=...)` only; `push_branch` on port deferred to `T016`), extract `src/asf/integrations/hosting/ci_status.py`, implement `verify_access()`, `remote_branch_head()`, and SHA-filtered `pipeline_status(commit_sha=...)` in `src/asf/integrations/hosting/gitlab.py` and `src/asf/integrations/hosting/github.py`, plus opt-in local GitLab smoke test in `tests/integration/test_gitlab_smoke.py` | **Covers**: `FR-014`, `FR-017` | **Deps**: `T006`
- [x] **T008** Extract `CI_ESCALATED` (`StageKind.ESCALATED`, `Trigger.ESCALATE` from `ci`, `Trigger.RESUME` -> `ci`, `Trigger.CANCEL` -> `CANCELLED`) into new module `src/asf/orchestrator/ci_escalation.py`; add thin call site in `src/asf/orchestrator/engine.py` without increasing baseline function size/complexity | **Covers**: `FR-017` | **Deps**: `T003a`
- [x] **T009** Guard `resume_escalated_run` when `agent_id is None` (keeping `approve_escalated_run` guard blocking `CI_ESCALATED`) in `src/asf/api/service/escalation_ops.py` and clear `budget` on `CI_ESCALATED` in `src/asf/api/service/review_state.py` (so `src/asf/api/service/now_activity.py` surfaces `phase="ESCALATED"`, `attempt=None`, and the `WORKFLOW_ESCALATED` waiting reason) | **Covers**: `FR-017` | **Deps**: `T008`
- [x] **T010** Implement 120s CI grace (`PIPELINE_PENDING_CREATION`) + `PIPELINE_UNKNOWN` -> `CI_ESCALATED` in new module `src/asf/integrations/hosting/ci_gate.py` with thin call site in `src/asf/integrations/hosting/actions.py`, shared provider/pre-flight in `src/asf/integrations/hosting/provider_source.py`, and pre-flight wiring in `src/asf/api/service/commands.py` (pulled `last_pushed_commit_sha` & `pushed_at` from `T012`; touched `platform.py`, `software-development.yaml`, `execution.py`, `ci_push_state.py`, `ci_gate.py`, `provider_source.py`, `commands.py`, `queue.py`, `driver.py`, `ci_escalation.py`) | **Covers**: `FR-014`, `FR-017`, `SC-004` | **Deps**: `T003b`, `T007`, `T009`

---

## Phase 2 (P2): Shared Branch Naming (`WorkflowExecution.branch_name`) & Legacy/Resume Compatibility

- [x] **T011** [P] Write failing unit tests in `tests/unit/test_worktree_branches.py` and `tests/unit/test_api_run_details.py` asserting: `branch_for_run(task_id, run_id)` sanitization/120-char cap; `WorkflowExecution.branch_name` ignores caller-provided `context["branchName"]`; a resumed run (new `run_id`) gets a new `branch_name` and does not inherit `pushed_commits`; legacy `branch_name=None` falls back cleanly; fast-forward retry passes when `pushed_commits` proves ownership vs safe `FAILED` on unrelated collision; base divergence stops push; and API `run details` exposes `branchName`, `lastPushedCommitSha`, `changeRequestUrl` (`SC-005`) | **Covers**: `FR-006`, `FR-007`, `FR-008`, `FR-016`, `SC-005` | **Deps**: `T010`
- [x] **T012** Add typed `WorkflowExecution` fields (`branch_name`, `base_commit_sha`, `pushed_commits`, `last_pushed_commit_sha`, `pushed_at`, `excluded_files`, `change_request`, all defaulting to `None`/empty and never copied from `run.context` or across resume-as-new-run) in `src/asf/orchestrator/engine.py`; place `branch_for_run(task_id, run_id)` in new module `src/asf/tools/worktree_retention.py` with thin call sites replacing `asf/{run_id}` and `branch_for_task` in `src/asf/tools/worktree.py`, `src/asf/integrations/hosting/actions.py`, and `src/asf/api/service/commands.py` (keeping baseline `ensure`/`build_hosting_actions` metrics flat) | **Covers**: `FR-006`, `FR-007` | **Deps**: `T011`
- [x] **T013** Implement `remote_branch_head` base divergence & `WorkflowExecution.pushed_commits` ownership checks (fast-forward retry vs collision fail) in `src/asf/integrations/hosting/ci_gate.py` (thin call from `actions.py`) and expose `branchName`, `lastPushedCommitSha`, `changeRequestUrl` from `WorkflowExecution` in `src/asf/api/service/queries.py` | **Covers**: `FR-006`, `FR-008`, `FR-016`, `SC-005` | **Deps**: `T012`

---

## Phase 3 (P3): Sequential Per-Item Push (Worktree `push_branch` & `direct`/`remote-only` `push_changeset`)

- [x] **T014** [P] Write failing unit tests in `tests/unit/test_worktree_push.py` verifying: primary checkout (`git status` + uncommitted edits) is identical before and after run (`SC-001`), 3-item sequential worktree `git push` preserves modify/delete/rename commits in order (`SC-002`), two concurrent runs on the same project stay isolated without cross-run contamination (`SC-003`), and zero-change runs skip push (`FR-011`) | **Covers**: `FR-005`, `FR-009`, `FR-011`, `SC-001`, `SC-002`, `SC-003` | **Deps**: `T013`
- [x] **T015** [P] Write failing tests for git+`direct`+hosting and `remote-only` runs (3-item run with overlapping file paths verifying `run.item_results` vs `run.artifacts["CODE"]` deduplication, sequential item commits (`SC-002`), collision check, and non-git direct rollback) in `tests/unit/test_hosting_actions.py` and `tests/integration/test_orchestrator_chain.py` | **Covers**: `FR-003`, `FR-004`, `FR-009`, `SC-002` | **Deps**: `T013`
- [x] **T016** Implement `HostingProvider.push_branch` (using `git_push.py` `GIT_ASKPASS` + fast-forward only) in `src/asf/integrations/hosting/git_push.py`, `src/asf/integrations/hosting/gitlab.py`, and `src/asf/integrations/hosting/github.py` | **Covers**: `FR-005`, `FR-009`, `FR-014` | **Deps**: `T014`
- [x] **T017** Wire `worktrees` into `build_map_hosting_actions` via thin call in `src/asf/api/demo.py`; implement worktree `push_branch` vs deduplicated `run.task_order` over `run.item_results` -> sequential `push_changeset` + empty-change skip in `src/asf/integrations/hosting/ci_gate.py` with thin call site in `src/asf/integrations/hosting/actions.py` | **Covers**: `FR-003`, `FR-004`, `FR-009`, `FR-011`, `SC-001`, `SC-002`, `SC-003` | **Deps**: `T015`, `T016`

---

## Phase 4 (P4): Pre-Push File Filtering, Secret Scan & Excluded-File Disclosure

- [x] **T018** [P] Write failing tests for pre-push `scan_secrets` across all passing checkpoints before any push, `.env` fail vs `.env.example`/`.env.sample` pass, binary (`\x00`), `>1 MB`, `>200`-file run limit, staging only valid `ChangeSet` paths, and `excluded_files` disclosure in `run details` + `Verification`/`Risk` in `tests/unit/test_pre_push_validation.py` and `tests/unit/test_hosting_description.py` | **Covers**: `FR-010`, `FR-012`, `FR-013` | **Deps**: `T017`
- [x] **T019** Implement `ChangeSet`-path staging + `git check-ignore` / out-of-scope detection and pre-push `scan_secrets`, `.env*`, binary, `1 MB`, and `200`-file checks across all passing checkpoints in new module `src/asf/integrations/hosting/pre_push_check.py` and `src/asf/tools/worktree_retention.py`, with thin call sites replacing `git add -A` in `src/asf/tools/worktree.py`, `src/asf/tools/local.py`, and `src/asf/integrations/hosting/actions.py` | **Covers**: `FR-012`, `FR-013` | **Deps**: `T018`
- [x] **T020** Disclose `WorkflowExecution.excluded_files` and `testDecisions` (operator skips) in `src/asf/integrations/hosting/description.py` (`Verification` & `Risk`) and `src/asf/api/service/queries.py` (`run details`) | **Covers**: `FR-010`, `FR-012`, `FR-016` | **Deps**: `T019`

---

## Phase 5 (P5): 7-Day Retention (`WorkflowExecution.finished_at`) & Periodic Cleanup

- [x] **T021** Write failing tests for `WorkflowExecution.finished_at` persistence (typed field in `executions.payload` JSON — no SQL migration, legacy `finished_at=None` readable), 7-day retention in `finish()`, startup `sweep()`, and periodic sweep without restart, plus verifying runs at `CI_ESCALATED` or with `change_request["state"] == "open"` are NEVER pruned while `closed without merging` falls under 7-day retention in `tests/unit/test_worktree_retention.py` | **Covers**: `FR-015` | **Deps**: `T020`
- [x] **T022** Add `finished_at: datetime | None = None` to `WorkflowExecution` (never copied from `run.context` or across resume) via thin helper in `src/asf/orchestrator/ci_escalation.py` called from `src/asf/orchestrator/engine.py`; add `branchRetentionDays` (default 7) in `src/asf/configuration/project.py` | **Covers**: `FR-015` | **Deps**: `T021`
- [x] **T023** Implement 7-day `finish()` / `sweep_expired()` logic (using `WorkflowExecution.finished_at`, skipping `CI_ESCALATED` and `change_request["state"] == "open"`) in `src/asf/tools/worktree_retention.py` (thin calls from `src/asf/tools/worktree.py` keeping `sweep` flat) and register 1-hour periodic sweep in new module `src/asf/api/retention_loop.py` (thin call from `src/asf/api/demo.py`) | **Covers**: `FR-015` | **Deps**: `T022`

---

## Phase 6 (P6): Dashboard UI (`CI_ESCALATED` & Excluded Files)

- [x] **T024** Write failing dashboard tests for `CI_ESCALATED` showing only `Re-check CI` + `Cancel` (no `Approve anyway`, no guidance) and `run details` displaying `branchName`, `lastPushedCommitSha`, `changeRequestUrl`, and `excludedFiles` (`SC-005`) in `apps/dashboard/tests/escalationActions.test.ts` and `apps/dashboard/tests/workflowStatus.test.ts` | **Covers**: `FR-012`, `FR-016`, `FR-017`, `SC-005` | **Deps**: `T023`
- [x] **T025** Update `apps/dashboard/src/types/workflow.ts`, `apps/dashboard/src/lib/escalationActions.ts`, and `apps/dashboard/src/components/workflows/EscalatedPanel.tsx` to gate `CI_ESCALATED` actions (`Re-check CI` + `Cancel` only) | **Covers**: `FR-017` | **Deps**: `T024`
- [x] **T026** Update `apps/dashboard/src/components/common/Badge.tsx` and `apps/dashboard/src/components/workflows/WorkflowDiagnostics.tsx` to display `excludedFiles` and traceability fields (`branchName`, `lastPushedCommitSha`, `changeRequestUrl`) | **Covers**: `FR-012`, `FR-016`, `SC-005` | **Deps**: `T025`

---

## Phase 7 (P7 — ALWAYS LAST): Flip New Project Default to `auto`

- [x] **T027** Write failing tests confirming newly created projects default `workspaceMode` to `auto` while existing saved profiles retain their explicit `workspaceMode` in `tests/unit/test_project_defaults.py` and `apps/dashboard/tests/projectFormAttrs.test.ts` | **Covers**: `FR-001`, `FR-002` | **Deps**: `T026`
- [x] **T028** Set `NEW_PROJECT_WORKSPACE_MODE = "auto"` in `src/asf/configuration/project.py` and default `workspaceMode` to `'auto'` in `apps/dashboard/src/components/projects/ProjectForm.tsx` | **Covers**: `FR-001`, `FR-002` | **Deps**: `T027`

---

## Traceability Matrix (FR / SC → Tasks)

| Requirement | Covering Tasks (Test → Impl) |
| :--- | :--- |
| `FR-001` | `T027` → `T028` |
| `FR-002` | `T027` → `T028` |
| `FR-003` | `T015` → `T017` |
| `FR-004` | `T015` → `T017` |
| `FR-005` | `T014` → `T016` |
| `FR-006` | `T011` → `T012`, `T013` |
| `FR-007` | `T011` → `T012` |
| `FR-008` | `T011` → `T013` |
| `FR-009` | `T014`, `T015` → `T016`, `T017` |
| `FR-010` | `T018` → `T020` |
| `FR-011` | `T014` → `T017` |
| `FR-012` | `T018`, `T024` → `T019`, `T020`, `T026` |
| `FR-013` | `T018` → `T019` |
| `FR-014` | `T001`, `T002`, `T003b` → `T004`, `T005`, `T006`, `T007`, `T010`, `T016` |
| `FR-015` | `T021` → `T022`, `T023` |
| `FR-016` | `T011`, `T024` → `T013`, `T020`, `T026` |
| `FR-017` | `T002`, `T003a`, `T003b`, `T024` → `T005`, `T007`, `T008`, `T009`, `T010`, `T025` |
| `SC-001` | **Test**: `T014` → **Impl**: `T017` |
| `SC-002` | **Test**: `T014`, `T015` → **Impl**: `T017` |
| `SC-003` | **Test**: `T014` → **Impl**: `T017` |
| `SC-004` | **Test**: `T001`, `T003b` → **Impl**: `T010` |
| `SC-005` | **Test**: `T011`, `T024` → **Impl**: `T013`, `T026` |

## High-Risk Tasks Requiring Manual Review

- **T004** (`src/asf/api/hosting_tokens.py`): Windows ACL (`icacls`) vs POSIX `0o600` permission hardening on `hosting_tokens.json`.
- **T005 / T006 / T016** (`git_push.py`, `gitlab.py`, `github.py`): `GIT_ASKPASS` `.cmd`/`.sh` execution, `git push --dry-run`, `bandit` SAST verification, zero token leakage, and fail-closed self-signed TLS.
- **T008 / T009** (`ci_escalation.py`, `engine.py`, `escalation_ops.py`): `CI_ESCALATED` state-machine wiring and ensuring `approve_escalated_run` can never bypass CI.
- **T012** (`engine.py`, `worktree_retention.py`, `actions.py`, `commands.py`): Typed `WorkflowExecution` fields (`branch_name`, `finished_at`) isolated from `run.context` and resume-as-new-run.
- **T019** (`pre_push_check.py`, `worktree_retention.py`, `worktree.py`, `actions.py`): Replacing `git add -A` with `ChangeSet`-only staging and pre-push `scan_secrets` across all passing checkpoints.
- **T023** (`worktree_retention.py`, `retention_loop.py`, `demo.py`): Retention sweep must never delete branches at `CI_ESCALATED` or with `change_request["state"] == "open"`.
- **T028** (`project.py`, `ProjectForm.tsx`): Flipping new-project default to `auto` without altering existing profiles.
