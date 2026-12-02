# Implementation Plan: Task Branch Selection, Working-Branch CI Gate, Post-CI Merge & Teams Report

**Branch**: `013-task-branch-merge-flow` | **Date**: 2026-12-01 | **Spec**: [spec.md](file:///e:/develops/JAVA/MyAgents/specs/013-task-branch-merge-flow/spec.md)

## Summary

Implement end-to-end branch selection, isolated working-branch CI gating, post-CI local merge & target push, and Teams `What / Why / How / Risk` reporting:
1. `GET /projects/{project_id}/branches` lists local Git branches (`refs/heads/*`) and current checked-out branch (`null` on detached `HEAD` or non-Git).
2. Dashboard `TaskForm` loads branches on project change (ignoring stale responses on project switch) and submits the chosen branch as both `baseRef` and `targetBranch` to `POST /runs`.
3. Workspace execution uses `asf/<task-slug>-<run-id>` (Resume reuses existing branch; Retry creates a new run/branch; never overwrites).
4. Strict post-test order: local test pass -> push working branch to `origin` -> monitor CI gate for exact pushed commit `C` (project-configured required checks, 15m configurable timeout, 0/pending checks never pass) -> handle `targetBranch` drift by merging `targetBranch` into working branch and re-running test + CI -> merge exact CI-verified commit `C` into local `targetBranch` -> push `targetBranch` to `origin` (no auto PR/MR, no force push, no auto-rollback).
5. Dispatch sanitized `What / Why / How / Risk` Teams report on all terminal outcomes; distinguish `PUSH_TARGET_FAILED` (merge ok, push failed) from `COMPLETED_WITH_WARNINGS` (`merge_target` + `push_target` ok, `teams_report` failed).

## Technical Context

- **Language/Version**: Python 3.13 (backend), TypeScript / React + Vite + Node `node:test` (dashboard)
- **Primary Dependencies**: FastAPI, Pydantic v2, Git CLI (`run_git`), existing hosting adapters (`src/asf/integrations/hosting/`), Teams integration (`src/asf/integrations/teams/`), React 18
- **Storage**: MariaDB execution store (`WorkflowExecution` JSON/columns), YAML project profiles (`projects/*.yaml`)
- **Testing**: `pytest` (isolated temp Git repos + fake hosting/Teams transports), `node --experimental-strip-types --test`
- **Constraints**: `AGENTS.md` & `.specify/memory/constitution.md` (max 30 lines/fn, max 4 params, complexity <= 10, max 500 lines/file, shared constants in `src/asf/common/constants/`, reuse `redact_text`, fail closed).

## Constitution Check

- **I. Code Structure & Readability**: New backend logic placed in focused modules (`src/asf/tools/branch_integration.py`, `src/asf/integrations/teams/report_notifier.py`) and small helpers so no baselined file (`engine.py`, `app.py`, `worktree.py`, `TaskForm.tsx`) grows past ratchet limits.
- **II. Security First**: No force pushes; no shell string interpolation (`run_git` argv list); `redact_text` + path-stripping on all Teams payloads and UI error details; fail closed on missing ref, branch protection, 0/pending CI checks, or dirty tree.
- **III. Verification Gates**: Python (`ruff check`, `ruff format --check`, `mypy src`, `bandit`, `check_code_structure.py`, `gitleaks`, `pytest`) and Dashboard (`npm run build`, `npm test`, `eslint`, `prettier`) required before completion.
- **V. No Hardcoding & Shared Constants**: New error codes, integration step keys, and default CI timeout (`900`s) live in `src/asf/common/constants/` (`errors.py`, `limits.py`) and shared TS types/constants.

## Project Structure & Module Map

### Backend (Python)
1. **Shared Constants & Config**:
   - `src/asf/common/constants/limits.py`: `DEFAULT_CI_TIMEOUT_SECONDS = 900`.
   - `src/asf/common/constants/errors.py`: `PUSH_WORKING_BRANCH_FAILED`, `CI_GATE_MISSING`, `CI_FAILED`, `CI_TIMEOUT`, `MERGE_CONFLICT`, `DIRTY_WORKTREE`, `PUSH_TARGET_FAILED`.
   - `src/asf/configuration/project.py`: `requiredCiChecks: list[str]`, `ciTimeoutSeconds: int`, `teamsWebhookEnv` / `teamsChannel`.
2. **Branch Discovery & Safe Merge/Push** (`src/asf/tools/branch_integration.py` — new, plus thin hooks in `src/asf/tools/worktree.py` & `src/asf/tools/local.py`):
   - `list_project_branches(repo_path)` -> `{isGitRepo, branches, currentBranch}`.
   - `push_working_branch(worktree, branch)` -> returns `pushedCommitSha` or raises classified `WorktreeError`.
   - `sync_working_branch_with_target(worktree, project_root, target_branch)` -> detects `targetBranch` drift and merges `targetBranch` into working branch cleanly.
   - `merge_and_push_target(project_root, working_branch, verified_sha, target_branch)` -> serialized across processes (file lock) and threads; checks clean tree, local/remote `targetBranch` divergence, exact `verified_sha`, local merge, and non-force `git push origin <target_branch>`.
3. **CI Gate Monitoring & Workflow Integration** (`src/asf/integrations/hosting/ci_gate.py` & `src/asf/orchestrator/engine.py`):
   - Poll provider checks/pipelines for exact `pushedCommitSha` up to `ciTimeoutSeconds`; fail closed on `0` checks, missing `requiredCiChecks`, failed check, or pending-at-timeout.
   - `WorkflowExecution` / `RunState` / `WorkflowStatus`: track `targetBranch`, `workingBranch`, `pushedCommitSha`, `ciVerifiedCommitSha`, `integrationSteps`, `teamsReportStatus`, and `COMPLETED_WITH_WARNINGS` support.
   - `resume_failed`: preserve `source.branch_name` so Resume reuses the run's existing branch.
4. **API & Teams Reporting**:
   - `src/asf/api/app.py` & `src/asf/api/service/`: `GET /projects/{project_id}/branches`, `POST /runs` accepting `baseRef`/`targetBranch` cleanly.
   - `src/asf/integrations/teams/report_notifier.py` (new): formats & posts sanitized `What / Why / How / Risk` Teams card on terminal outcomes; handles post-merge+push failure as `COMPLETED_WITH_WARNINGS` + `teamsReportStatus = FAILED`.

### Frontend (Dashboard)
1. `apps/dashboard/src/types/project.ts`, `task.ts`, `workflow.ts`: `ProjectBranchesResponse`, `StartRunInput.targetBranch`, `integrationSteps`, `teamsReportStatus`, `COMPLETED_WITH_WARNINGS`.
2. `apps/dashboard/src/services/api/contract.ts`, `httpApi.ts`, `mockApi.ts`: `listProjectBranches(projectId)` and `baseRef`/`targetBranch` in `runBody`.
3. `apps/dashboard/src/components/tasks/TaskForm.tsx` & `apps/dashboard/src/lib/workflowStatus.ts`: `<select>` for `targetBranch` with stale-response cancellation guard and status badge support for `COMPLETED_WITH_WARNINGS`.
