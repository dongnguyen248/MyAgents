# Data Model: Task Branch Selection, Working-Branch CI Gate, Post-CI Merge & Teams Report

**Feature**: `013-task-branch-merge-flow` | **Date**: 2026-12-01

## 1. `ProjectBranchSummary` (API Response for `GET /projects/{project_id}/branches`)
- `projectId: str`
- `isGitRepo: bool` — `False` when project has no local path or path is not a Git repository
- `branches: list[str]` — sorted local branches from `refs/heads/*` (`[]` when non-Git)
- `currentBranch: str | None` — currently checked-out branch (`None` on detached `HEAD` or non-Git)

## 2. `ProjectProfile` Extensions (`projects/*.yaml`)
- `repository.requiredCiChecks: list[str]` (optional, default `[]` meaning all checks/pipelines for commit `C` must pass, with at least 1 check present)
- `repository.ciTimeoutSeconds: int` (optional, default `900`, bounds `30..7200`)
- `configuration.teamsWebhookEnv: str | None` (environment-variable reference / `SecretRef` only; raw webhook URLs MUST NOT be stored in project YAML or logged)

## 3. `WorkflowExecution` / `RunBranchState` Extensions
- `base_ref: str | None` (`inputs.implement.ref`)
- `target_branch: str | None` (`context.targetBranch`)
- `branch_name: str | None` (`asf/<task-slug>-<run-id>`; preserved on `resume_failed`, newly generated on `retry_run`)
- `pushed_commit_sha: str | None` — exact SHA pushed to `origin/<workingBranch>` after local tests pass
- `ci_verified_commit_sha: str | None` — exact SHA that passed the CI gate on `origin/<workingBranch>`
- `integration_steps: dict[str, IntegrationStepState]` — keys: `test`, `push_working_branch`, `ci_gate`, `merge_target`, `push_target`, `teams_report`; values: `pending | running | passed | failed | skipped`
- `teams_report_status: Literal["PENDING", "SENT", "FAILED", "SKIPPED"] | None`

## 4. Terminal & Failure State Transitions
- `test` fail -> `FAILED` (no push, no CI, no merge) -> Teams report dispatched
- `push_working_branch` fail -> `FAILED` (`PUSH_WORKING_BRANCH_FAILED`) -> Teams report dispatched
- `ci_gate` missing / fail / timeout -> `FAILED` (`CI_GATE_MISSING` / `CI_FAILED` / `CI_TIMEOUT`) -> Teams report dispatched
- `targetBranch` drifted during CI -> merge `targetBranch` into working branch -> re-run `test` -> `push_working_branch` -> `ci_gate`
- `merge_target` conflict / dirty tree -> `FAILED` (`MERGE_CONFLICT` / `DIRTY_WORKTREE`) -> Teams report dispatched
- `merge_target` ok + `push_target` fail -> `FAILED` (`PUSH_TARGET_FAILED`, notes local `targetBranch` has unpushed merge commit) -> Teams report dispatched
- `merge_target` ok + `push_target` ok + `teams_report` ok -> `COMPLETED`
- `merge_target` ok + `push_target` ok + `teams_report` fail -> `COMPLETED_WITH_WARNINGS` (`teamsReportStatus = FAILED`)
