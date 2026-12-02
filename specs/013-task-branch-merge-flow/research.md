# Research: Task Branch Selection, Working-Branch CI Gate, Post-CI Merge & Teams Report

**Feature**: `013-task-branch-merge-flow` | **Date**: 2026-12-01

## 1. Local Branch Discovery (`GET /projects/{project_id}/branches`)

- **Decision**: Add a read-only branch-listing service method and FastAPI endpoint `GET /projects/{project_id}/branches` backed by `run_git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads")` and `run_git(repo, "symbolic-ref", "--short", "-q", "HEAD")`.
- **Rationale**: Reuses `run_git` in `src/asf/tools/worktree.py` (argv-only subprocess, no shell, timeout-bounded, sanitized errors). `symbolic-ref --short -q HEAD` returns exit 1 with empty stdout on detached `HEAD`, yielding `currentBranch = null` cleanly without guessing `main`. Non-Git folders or projects without `repository.path` return `{"isGitRepo": false, "branches": [], "currentBranch": null}`.
- **Alternatives considered**: Reading `.git/HEAD` and `.git/refs/heads` directly (misses packed-refs unless parsed separately; `git for-each-ref` handles both loose and packed refs).

## 2. Dashboard `targetBranch` Selection & Stale Response Guard

- **Decision**: Extend `TaskForm` (`apps/dashboard/src/components/tasks/TaskForm.tsx`) and `FactoryApi` (`apps/dashboard/src/services/api/contract.ts`, `httpApi.ts`, `mockApi.ts`) to fetch project branches when `projectId` changes, using a request-sequence/cancellation guard (`let active = true` + `AbortController` or request counter) so late responses from a previously selected project are discarded. Submit both `inputs.implement.ref = targetBranch` (`baseRef`) and `context.targetBranch = targetBranch`.
- **Rationale**: Keeps `httpApi.ts` `runBody` backward-compatible while passing `baseRef` and `targetBranch` explicitly to `POST /runs` and `POST /runs/bulk`. Prevents stale race conditions when switching projects rapidly.
- **Alternatives considered**: Loading branches only on form mount (fails when user changes `Project` dropdown).

## 3. Working Branch Naming, Resume & Retry (`asf/<task-slug>-<run-id>`)

- **Decision**: Reuse `branch_for_run(task_id, run_id)` in `src/asf/tools/worktree_retention.py` (`asf/<task-slug>-<run-id>`). On `Resume` (`Orchestrator.resume_failed`), carry forward `source.branch_name` (or reuse existing branch) instead of allocating a conflicting branch, while `Retry` (`FactoryService.retry_run`) starts a fresh run with a new `run_id` and `asf/<task-slug>-<new-run-id>`. `GitWorktreeWorkspace.ensure` checks branch ownership and fails closed if a brand-new run encounters an unexpected existing branch.
- **Rationale**: Guarantees Resume continues on the run's existing working branch and Retry never collides with or overwrites previous runs.
- **Alternatives considered**: `asf/<task-slug>` without `run_id` (rejected in spec Q3 due to retry/resume collisions).

## 4. Strict Gate Order: Local Test -> Push Working Branch -> CI Gate -> Target Drift Check -> Local Merge & Push `targetBranch`

- **Decision**:
  1. Run `spec -> plan -> tasks -> implement -> test` in the run's worktree. If tests fail, stop before push/CI/merge.
  2. Push `asf/<task-slug>-<run-id>` to `origin` without `--force` / `--force-with-lease` (`git push origin <workingBranch>`), recording `pushedCommitSha = C`.
  3. Poll the project's hosting provider (`github` / `gitlab` via `src/asf/integrations/hosting/`) for commit `C` up to `ciTimeoutSeconds` (default `900s` in `src/asf/common/constants/limits.py`). If `0` checks/pipelines have appeared yet, keep polling until `ciTimeoutSeconds` expires; if `0` checks exist at timeout, fail closed with `CI_GATE_MISSING` (never pass). Any pending/in-progress check at timeout fails closed with `CI_TIMEOUT`. If `requiredCiChecks` is configured on the project, every named check must be present and passed.
  4. Before merging into `targetBranch`, `git fetch origin <targetBranch>` and check local `targetBranch` vs `origin/<targetBranch>`: if `origin/<targetBranch>` and local `targetBranch` have diverged (neither is ancestor of the other) or local is behind remote without fast-forward, fail closed (`REMOTE_DIVERGED`). If `targetBranch` has commits not yet in the working branch, merge `targetBranch` into the working branch (no rebase/force-push), re-run local tests, push, and re-verify CI on the new commit.
  5. Serialize per-repo/target-branch integration across threads AND processes using a cross-process file lock (`<worktrees_root>/.locks/<repo-hash>-<target>.lock`) plus an in-process `threading.Lock`, verify the working branch head is still the exact CI-verified commit `C`, merge into local `targetBranch` (aborting cleanly on conflict or dirty working tree), and push `targetBranch` to `origin` without `--force` and without auto-creating a PR/MR.
- **Rationale**: Reuses existing hosting provider adapters and `validate_worktree_for_push` / `git_push.py` patterns while enforcing fail-closed guarantees on missing/pending CI, target drift, conflicts, dirty trees, and branch protection.
- **Alternatives considered**: Rebasing working branch on target drift (rejected because it requires force-pushing the working branch).

## 5. Distinct Partial-Success States & Post-Completion Teams Report

- **Decision**:
  - Track integration sub-step statuses (`test`, `push_working_branch`, `ci_gate`, `merge_target`, `push_target`, `teams_report`) and distinct error codes (`PUSH_WORKING_BRANCH_FAILED`, `CI_GATE_MISSING`, `CI_FAILED`, `CI_TIMEOUT`, `INTEGRATION_UNAVAILABLE`, `MERGE_CONFLICT`, `DIRTY_WORKTREE`, `PUSH_TARGET_FAILED`).
  - If `merge_target` succeeded and `push_target` failed (e.g., `PROTECTED_BRANCH` or `REMOTE_DIVERGED`), stop at `FAILED` (`PUSH_TARGET_FAILED`) without rolling back local `targetBranch`, and state that local `targetBranch` holds the merged commit unpushed to `origin`.
  - Dispatch a `What / Why / How / Risk` summary card via the project/environment Teams webhook (`src/asf/integrations/teams/`) on all terminal outcomes (`COMPLETED`, `FAILED`, `BLOCKED`, `CANCELLED`), redacting secrets (`redact_text`) and stripping internal filesystem paths. If both `merge_target` and `push_target` succeeded and only `teams_report` fails, record `teamsReportStatus = FAILED` and mark the run `COMPLETED_WITH_WARNINGS` without rolling back.
- **Rationale**: Preserves truthful partial state and reuses `src/asf/integrations/teams/` and `src/asf/agents/_shared/security.py` (`redact_text`).
- **Alternatives considered**: Rolling back local merge on push or Teams failure (explicitly prohibited by spec).
