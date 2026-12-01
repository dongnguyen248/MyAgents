# Implementation Plan: Isolated Run Branches and Full-Run Remote Push

**Branch**: `009-worktree-branch-sync` | **Date**: 2026-11-30 | **Spec**: [spec.md](file:///e:/develops/JAVA/MyAgents/specs/009-worktree-branch-sync/spec.md)

**Input**: Feature specification from `/specs/009-worktree-branch-sync/spec.md`

## Summary

Deliver end-to-end branch isolation, multi-item checkpoint pushing, pre-push security/file filtering, commit-SHA CI matching, pre-flight credential validation, and 7-day retention for failed/cancelled runs.

**Primary Architecture Decision (P1 Chosen over P2)**:
- **Chosen (P1 — Native Git Worktree Push via `HostingProvider` with Official ChangeSet API Fallback)**:
  - For git-backed projects with an isolated worktree (`effective_mode == "worktree"`), `actions.py` resolves the run's worktree path via `worktrees.worktree_path(project_id, run_id)` and delegates pushing to `HostingProvider.push_branch(...)` (`src/asf/integrations/hosting/ports.py`), keeping all external git/hosting I/O behind the `integrations/` boundary.
  - **Second Official Push Path (Accumulated ChangeSet API)**: Projects with `repository.path` as git but `workspaceMode="direct"` (including existing projects keeping `direct`) and remote-only projects (`repository.path` unset) have no worktree; they use the accumulated `ChangeSet` API path (`HostingProvider.push_changeset`), enforcing the exact same guarantees: sequential commits ordered by `run.task_order`, collision-safe branch checks (`remote_branch_head`), pre-push secret/binary/size gates, and recording `branchName`/`lastPushedCommitSha`/`changeRequest` in `run details`.
- **Rejected (P2 for all projects)**: Using `push_changeset` REST API even when a local worktree exists discards tested worktree commits, bypasses native git ancestry/fast-forward checks, and risks drift between locally tested files and API-uploaded payloads.

## Technical Context

**Language/Version**: Python 3.11+ (backend), TypeScript / React 18 (dashboard)
**Primary Dependencies**: FastAPI, Pydantic v2, standard library `subprocess` / `urllib` (no new external dependencies)
**Storage**: MariaDB / InMemoryStore (`WorkflowExecution`), JSON token store (`hosting_tokens.json`), YAML project profiles (`projects/*.yaml`)
**Testing**: `pytest -q` (Python unit/integration), `npm test` + `npm run build` (dashboard)
**Target Platform**: Windows 11 + Linux CI runners
**Project Type**: Web service (FastAPI backend) + SPA (React Vite dashboard)
**Constraints**: Max 30 lines/function, max complexity 10, max 4 params (`AGENTS.md` / `check_code_structure.py`), fail-closed security (`scan_secrets`, `redact_text`), no token exposure in URLs/logs/git config

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Gate | Status | Notes |
| :--- | :--- | :--- |
| I. Code Structure & Readability | PASS | New git-push, CI-gate, pre-push validation, retention, and escalation logic are placed in **new small collaborator modules** (`git_push.py`, `ci_gate.py`, `pre_push_check.py`, `ci_escalation.py`, `worktree_retention.py`, `retention_loop.py`) so baseline files (`engine.py`, `actions.py`, `worktree.py`, `local.py`, `demo.py`, `graph.py`) only add thin call sites without increasing line count or complexity. |
| II. Security First | PASS | Reuses `scan_secrets` and `redact_text` (`src/asf/agents/_shared/security.py`); credentials passed via process env + executable `GIT_ASKPASS` (never in script body, URLs, argv, logs, or `.git/config`); TLS self-signed certs fail closed (never disable `sslVerify`); token file permissions hardened; `bandit -c .bandit -r src` verified with zero blanket suppressions. |
| III. Verification Gates | PASS | Full Python (`ruff`, `mypy`, `bandit`, `pytest`, `check_code_structure.py`) and Dashboard (`build`, `test`, `lint`, `format:check`) gates planned; no new dependencies added. |
| IV. Git & PR Discipline | PASS | Plan-only turn; no product code or git branches modified. |

## Quality Gates

Every phase and task MUST pass the repository's CI gates (per `AGENTS.md` and `.github/workflows/ci.yml`) with real command output recorded:

- **Lint & Format**: `ruff check src tests harness` and `ruff format --check src tests harness`
- **Type Check**: `mypy src` (strict mode on `asf.orchestrator.*`, `asf.state_machine.*`, `asf.approval.*`)
- **SAST Security Scan**: `bandit -c .bandit -r src -q` (respects `.bandit` skips `B101/B110/B112/B310/B404/B603/B607/B608`; all other warnings—such as `B602` `shell=True`, `B108` insecure temp files, `B105/B106` hardcoded secrets, `B501` unverified TLS—fail CI; no unapproved `# nosec` suppressions)
- **Tests & Coverage**: `pytest -q` (CI runs `--cov=asf --cov-report=term-missing`)
- **Code Structure Ratchet**: `python scripts/check_code_structure.py --baseline .code-structure-baseline.json`
  - **Limits**: max 30 lines/function (target <=20), max 4 parameters (use dataclass/DTO), max nesting depth 3, max cyclomatic complexity 10; max 300 lines/class, 10 public methods, 7 injected dependencies/fields; max 500 lines/file, one main class per file.
  - **Ratchet rule (`AGENTS.md` "When limits are exceeded")**: Existing violations in `.code-structure-baseline.json` (`engine.py`, `actions.py`, `worktree.py`, `local.py`, `demo.py`, `graph.py`) MUST NOT grow worse, and new violations are blocked. Whenever a baseline function (`run_pipeline`, `build_hosting_actions`, `ensure`, `sweep`, `Orchestrator.__init__`, etc.) must be modified, extract helpers into new small modules so the baseline function's line count and complexity do not increase.
- **Dashboard (`apps/dashboard`)**: `npm run build`, `npm test`, `npm run lint`, `npm run format:check`

## Project Structure

### Documentation (this feature)

```text
specs/009-worktree-branch-sync/
├── spec.md              # Feature specification (clarified 2026-11-30)
├── plan.md              # This file
├── research.md          # Codebase evidence, external doc citations & P1/P2 decisions
├── data-model.md        # Entities, branch naming, retention & deduplication model
├── quickstart.md        # Verification scenarios & gate commands
├── checklists/
│   └── requirements.md  # Spec quality checklist (16/16 PASS)
└── contracts/
    └── hosting-and-run-contract.md
```

### Source Code (repository root)

```text
src/asf/
├── api/
│   ├── demo.py                      # Pass worktrees to hosting actions, 1h periodic retention sweep
│   ├── hosting_tokens.py            # Hardened file permissions (0o600 / Windows user ACL)
│   └── service/
│       ├── commands.py              # Pre-flight verify_access() & branchName setup
│       ├── escalation_ops.py        # Guard resume_escalated_run for CI_ESCALATED (agent_id=None)
│       ├── now_activity.py          # Blocked/waiting reason exposure for CI_ESCALATED
│       └── queries.py               # Run details: branchName, lastPushedCommitSha, excludedFiles, skips
├── configuration/
│   └── project.py                   # NEW_PROJECT_WORKSPACE_MODE = "auto", branchRetentionDays
├── integrations/hosting/
│   ├── actions.py                   # Worktree push vs accumulated ChangeSet push, 2-min CI grace
│   ├── description.py               # Excluded files disclosure in Verification & Risk
│   ├── git_push.py                  # Shared GIT_ASKPASS (.cmd/.sh) push & dry-run write check helper
│   ├── github.py                    # push_branch, verify_access, SHA-based pipeline_status, remote_branch_head
│   ├── gitlab.py                    # push_branch, verify_access, SHA-based pipeline_status, remote_branch_head
│   └── ports.py                     # HostingProvider.push_branch, verify_access, remote_branch_head, pipeline_status(commit_sha)
├── orchestrator/
│   └── engine.py                    # Persist finishedAt, add CI_ESCALATED stage + Trigger.ESCALATE on CI_BLOCKED
└── tools/
    ├── worktree.py                  # Shared branch_for_run, 7-day retention in finish/sweep
    └── local.py                     # Stage valid ChangeSet paths + detect ignored/out-of-scope files

apps/dashboard/src/
├── components/projects/ProjectForm.tsx        # Default workspaceMode = 'auto' for new projects
├── components/workflows/EscalatedPanel.tsx    # Hide 'Approve anyway' & guidance for CI_ESCALATED; show Re-check CI + Cancel
├── lib/escalationActions.ts                   # Button gating for CI_ESCALATED
├── types/workflow.ts                          # WorkflowStatus / phase alignment if needed
└── components/common/Badge.tsx                # Status badge rendering verification

tests/
├── unit/test_hosting_*.py           # SHA CI, grace period, verify_access, push_branch, direct+git+hosting, excluded disclosure
├── unit/test_worktree*.py           # Branch naming, 7-day finish/sweep/periodic retention
└── integration/test_orchestrator*.py
```

## Key Technical Decisions

1. **P1 (`HostingProvider.push_branch` from Worktree) + Official Accumulated ChangeSet Path (`direct` + `remote-only`)**:
   - Worktree lookup: `demo.py` passes `worktrees` to `build_map_hosting_actions`; `actions.py` checks `worktrees.has_worktree(project_id, run_id)` and resolves `worktrees.worktree_path(project_id, run_id)`.
   - `HostingProvider.push_branch(...)` (`ports.py`, `gitlab.py`, `github.py`, `git_push.py`) executes `git push` behind the `integrations/` port, keeping external I/O encapsulated.
   - **Direct-mode git projects & remote-only projects** (`has_worktree == False`): use the accumulated `ChangeSet` API path (`push_changeset`), collecting items by iterating `run.task_order` over `run.item_results` (deduplicating against `run.artifacts["CODE"]`, since `engine.py:_next_item` already writes the final item into `run.item_results` before returning `False`), falling back to `[run.artifacts["CODE"]]` only when `run.item_results` is empty.
   - Affected files: `ports.py`, `gitlab.py`, `github.py`, `git_push.py`, `actions.py`, `demo.py`, `local.py`, `engine.py`, `test_hosting_actions.py`, `test_orchestrator_chain.py`.

2. **Git Push Auth (`GIT_ASKPASS`), Write-Scope `verify_access()`, and Self-Signed TLS**:
   - **Auth**: `git_push.py` invokes `git` with `-c credential.helper=` and `GIT_ASKPASS` pointing to an executable `.cmd` (Windows) or `.sh` (POSIX) helper that echoes `%ASF_GIT_ASKPASS_TOKEN%` / `$ASF_GIT_ASKPASS_TOKEN` from `subprocess` process environment only. Token never appears in the script file, argv, remote URL, `.git/config`, or logs; outputs are scrubbed via `redact_text`.
   - **`verify_access()`**: Because GitLab (`write_repository` vs `api`) and GitHub (fine-grained `Contents: Read and write` vs classic `repo`) separate REST API scopes from git-over-HTTP scopes, `verify_access()` verifies BOTH REST API access AND real git write capability (e.g., `git push --dry-run` against the target remote when a local git repo exists).
   - **Self-hosted GitLab self-signed TLS**: Fail closed with an explicit TLS certificate error advising CA bundle / `GIT_SSL_CAINFO` configuration; never disable `http.sslVerify` or TLS verification.
   - Affected files: `git_push.py`, `gitlab.py`, `github.py`, `ports.py`, `commands.py`.

3. **`CI_ESCALATED` Stage & Dashboard/Operator Guardrails**:
   - The stage graph currently generates `{step}_ESCALATED` only for steps with `requires_approval=True`; `ci` has `requires_approval=False`. Add `CI_ESCALATED` (`StageKind.ESCALATED`, mapped to `ESCALATED` / `WAITING` in `status.py`) off the `ci` step with `Trigger.ESCALATE` on `UNKNOWN`/blocked CI, `Trigger.RESUME` -> `ci` (re-check CI), and `Trigger.CANCEL` -> `CANCELLED`.
   - **No "Approve anyway"**: `escalation_ops.py:approve_escalated_run` already rejects non-approval steps (`not step.requires_approval`). `resume_escalated_run` must guard `agent_id is None` (since `escalated_agent_id` returns `None` for `ci`) so it re-drives `ci` without attempting `deliver_guidance`.
   - **Dashboard**: Update `EscalatedPanel.tsx` and `escalationActions.ts` to hide `Approve anyway` and guidance fields when stage is `CI_ESCALATED`, showing only `Re-check CI` and `Cancel`; verify `WorkflowStatus` (`workflow.ts`) and `Badge.tsx` render `ESCALATED`/`WAITING` cleanly.
   - Affected files: `engine.py`, `escalation_ops.py`, `now_activity.py`, `EscalatedPanel.tsx`, `escalationActions.ts`, `workflow.ts`, `Badge.tsx`.

4. **Unified Branch Naming (`asf/<task-slug>-<run-id>`), Immutability & Resume Semantics**:
   - Replace `f"asf/{run_id}"` (`worktree.py:174,237`) and `branch_for_task` (`actions.py:49-52`) with shared `branch_for_run(task_id, run_id)` (sanitized `[a-z0-9-]`, max 120 chars).
   - Store `branch_name` (and `base_commit_sha`, `pushed_commits`, `last_pushed_commit_sha`, `pushed_at`, `finished_at`, `excluded_files`, `change_request`) as typed fields on `WorkflowExecution` (default `None`/empty), **never** in `run.context`. Caller-provided `context.branchName` is ignored and cannot override `WorkflowExecution.branch_name`. Pre-upgrade runs with `branch_name=None` fall back to legacy names.
   - **Resume-from-failed-run**: A run created by resuming from a failed run receives a new `run_id`, so it gets a **new** `branch_name` and starts a fresh branch/change request (never inheriting the failed run's `branch_name` or `pushed_commits`). Fast-forward retry (`Q2`) applies strictly to retrying the **same** `run_id` by comparing `remote_branch_head` against `run.pushed_commits`.
   - Affected files: `worktree.py`, `actions.py`, `commands.py`, `engine.py`.

5. **7-Day Retention, Pre-Push Validation, SHA CI, and New Project Default**:
   - Persist `WorkflowExecution.finished_at` on terminal transitions (`executions.payload` JSON — no SQL migration); enforce 7-day retention (`0` = immediate) across `finish()`, startup `sweep()`, and a 1-hour periodic background task in `demo.py`, skipping runs at `CI_ESCALATED` or with `change_request["state"] == "open"`.
   - Enforce `50` files/item and `200` files/run + `1 MB`/text file (assumption); replace blind `git add -A` (`worktree.py:219`) with `ChangeSet`-path staging + `git check-ignore` disclosure in `run details` and `description.py` Verification/Risk; run `scan_secrets` + `.env*`/binary/size checks across all passing checkpoints **before pushing any commit**.
   - Match CI by `commit_sha` with 120s grace (`PIPELINE_PENDING_CREATION`) and escalate `UNKNOWN` to `CI_ESCALATED`.
   - Harden `hosting_tokens.py` (`0o600` / Windows user ACL); set `NEW_PROJECT_WORKSPACE_MODE = "auto"` (`project.py:24`) and `ProjectForm.tsx` initial `workspaceMode = 'auto'`.

## Open Risks

- **Feature `011-commit-summary-what-why-how-risk` Commit Placement**: Needs clarification before `011` planning — under `009`'s sequential checkpoint push (`Q1=A`), decide whether the final task item's commit serves as both the item checkpoint and the `What / Why / How / Risk` summary commit, or whether a dedicated summary commit is appended at the end of the run.
- **Self-Hosted GitLab Self-Signed CA**: Users on local GitLab instances with self-signed certificates must configure their system/Git CA bundle (`GIT_SSL_CAINFO` / `SSL_CERT_FILE`), as `009` will fail closed rather than disabling TLS verification.
- **Windows Token File ACLs**: Standard `os.chmod` is insufficient on Windows; implementation must apply user-only ACLs (`icacls`) safely and verify in Windows tests.

## Complexity Tracking

No Constitution violations. All new logic will be decomposed into small helpers (`<=30` lines, `<=4` params) within existing module boundaries.
