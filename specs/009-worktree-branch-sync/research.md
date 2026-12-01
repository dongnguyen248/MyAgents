# Research & Codebase Evidence: 009 — Isolated Run Branches and Full-Run Remote Push

**Date**: 2026-11-30  
**Purpose**: Verified codebase observations, external documentation citations, and Phase 0 architecture decisions supporting `specs/009-worktree-branch-sync/plan.md`.

## Observed Current Behavior in Codebase

1. **Default Workspace Mode for New vs. Existing Projects**:
   - `src/asf/configuration/project.py`: defines `WORKSPACE_MODES = ("direct", "worktree", "auto")`, `DEFAULT_WORKSPACE_MODE = "auto"`, and `NEW_PROJECT_WORKSPACE_MODE = "direct"`.
   - `src/asf/api/service/commands.py` (`_with_new_project_defaults`): injects `workspaceMode: "direct"` when a new project is created without an explicit `repository.workspaceMode`, whereas existing profiles without the key fall back to `auto`.
   - `apps/dashboard/src/components/projects/ProjectForm.tsx` (`WorkspaceModeField`): defaults UI state to `'direct'` and already exposes `workspaceMode` editing for existing projects.
2. **Local Worktree vs. Remote Branch Naming & Multi-Item Push**:
   - `src/asf/tools/worktree.py` (`GitWorktreeWorkspace`): creates per-run worktrees on `asf/<run_id>` (`ensure` line 174, `remove` line 237), commits via `commit_all` using `git add -A` (line 219).
   - `src/asf/integrations/hosting/actions.py` (`branch_for_task` lines 49–52, `run_pipeline` line 90, `await_merge` line 171): derives remote branch as `asf/<task_id>` and pushes only the single `CODE` artifact passed in `request.artifacts`.
   - `src/asf/orchestrator/engine.py` (`_next_item` lines 816–823): writes `run.item_results[item_id]` for every item—including the final item **before** returning `False`—so `run.item_results` already contains all items and `run.artifacts["CODE"]` is a duplicate of the final item.
3. **Non-Git Local, Direct-Mode Git & Remote-Only Projects**:
   - `src/asf/tools/local.py` & `src/asf/tools/journal.py` (`DirectWorkspace`, `JournalStore`): when `workspaceMode="direct"` (including git repos configured as `direct` and non-git folders), `effective_mode` is `"direct"` and no worktree is created.
   - `src/asf/integrations/hosting/gitlab.py` & `github.py` (`push_changeset`): submit `ChangeSet` payloads via REST APIs without requiring a local worktree.
4. **Retention, Cleanup & Existing Direct-Mode Flag**:
   - `src/asf/tools/worktree.py` (`GitWorktreeWorkspace.finish` lines 243–257, `sweep` lines 259–298): removes `FAILED`/`CANCELLED` worktrees/branches immediately at run end (`finish`) and sweeps orphans only at startup (`sweep`). Neither tracks `finishedAt` nor runs periodically.
   - `src/asf/configuration/project.py` (`keep_changes_on_failure_of` lines 37–48): explicitly scoped to direct-mode undo journals only (`repository.keepChangesOnFailure`); does not conflict with isolated branch retention.
5. **CI Status, Retry Exhaustion & Escalation Guardrails**:
   - `src/asf/integrations/hosting/gitlab.py` (line 130) & `github.py` (lines 139, 161): query latest pipeline/check-runs by branch name rather than commit SHA.
   - `src/asf/integrations/hosting/actions.py` (lines 144–161): treats `pipeline is None` and `UNKNOWN` (`canceled`/`skipped`) as `_succeed`.
   - `src/asf/orchestrator/engine.py` (lines 648–652): on step failure/retry exhaustion (`maxAttempts: 120` in `workflow-definitions/software-development.yaml`), `Trigger.FAIL` moves run to `FAILED`.
   - `src/asf/api/service/escalation_ops.py`: `approve_escalated_run` (lines 134–139) rejects steps where `not step.requires_approval`; `escalated_agent_id` (lines 45–51) returns `None` when `step.produces` is empty (`ci` produces `[]`), so `resume_escalated_run` (lines 108–118) must guard `agent_id is None` before calling `deliver_guidance`.
   - `apps/dashboard/src/components/workflows/EscalatedPanel.tsx` & `apps/dashboard/src/lib/escalationActions.ts`: currently drive escalation buttons (`resume`, `approve`) and must hide `Approve anyway` / guidance for `CI_ESCALATED`.
6. **External Token Scope Evidence (GitLab & GitHub)**:
   - **GitLab Personal Access Token Scopes** (GitLab Docs — Personal Access Tokens): `write_repository` grants read/write access to repositories via **Git-over-HTTP** (`git clone`/`pull`/`push`) but **does not** grant REST/GraphQL API access; `api` grants full REST/GraphQL API access plus Git-over-HTTP. Conversely, a `read_api` token can read project metadata/pipelines via REST API while failing `git push` over HTTP.
   - **GitHub Personal Access Token Scopes** (GitHub Docs — Managing Personal Access Tokens): Fine-grained PATs separate repository permissions (`Contents: Read and write` for `git push` vs `Pull requests: Read and write` vs `Checks: Read`); Classic PATs require `repo` scope for private repo push. Therefore, REST API read checks alone cannot prove `git push` write capability.

## Phase 0 Architecture Decisions

### Decision 1: Worktree `push_branch` (P1) + Official Accumulated ChangeSet Path (`direct` & `remote-only`)
- **Chosen (P1)**: `HostingProvider.push_branch` pushes the real worktree branch (`asf/<task-slug>-<run-id>`) via `git push` behind the `integrations/` port using `GIT_ASKPASS` (`.cmd` on Windows / `.sh` on POSIX) reading `ASF_GIT_ASKPASS_TOKEN` from `subprocess` env. Projects without a worktree (git+`direct` and `remote-only`) use the accumulated `ChangeSet` API path (`push_changeset`), deduplicating `run.item_results` vs `run.artifacts["CODE"]`.
- **Rationale**: Preserves per-item commits (`Q1=A`), keeps external git/hosting I/O behind `integrations/`, supports fast-forward retry (`Q2`), and covers all 4 project modes consistently.
- **Alternatives Considered (P2)**: Replaying `ChangeSet`s via REST API for worktree projects was rejected because it discards tested local commits and loses native git ancestry checks.

### Decision 2: `CI_ESCALATED` (`StageKind.ESCALATED`) with Re-check CI + Cancel Only
- **Chosen**: Add `CI_ESCALATED` (`StageKind.ESCALATED` -> `ESCALATED` / `WAITING`) with `Trigger.RESUME` -> `ci` and `Trigger.CANCEL` -> `CANCELLED`, blocking `approve-anyway`.
- **Rationale**: Reuses `001-workflow-status-truthful` status/badge infrastructure while enforcing that CI gates cannot be bypassed by `approve anyway`.
