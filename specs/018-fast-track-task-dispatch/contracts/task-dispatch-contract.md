# API & UI Contract: Fast-Track Task Dispatch & Direct-Branch Delivery

**Feature**: `018-fast-track-task-dispatch`
**Date**: 2026-12-07

All changes are **additive and backward-compatible** (Constitution Principle XI). Existing clients omitting the new fields receive identical behavior to prior versions.

## 1. `POST /runs` and `POST /runs/bulk`

### Request Body (`RunBody`)

```json
{
  "taskId": "fix-null-check",
  "projectId": "my-project",
  "inputs": {
    "spec": { "requirement": "Handle null user id in auth helper." },
    "implement": { "ref": "master" }
  },
  "context": {
    "title": "Fix null check in auth helper",
    "priority": "HIGH",
    "workflowType": "bug-fix",
    "workflowProfile": "quick",
    "deliveryMode": "direct-push",
    "targetBranch": "master"
  }
}
```

### Validation Rules (HTTP 422 on violation)

| Rule | Condition | Error Message Pattern |
|---|---|---|
| Invalid `workflowProfile` | Not in `("full", "quick", "quick-review")` | `"workflowProfile must be one of: full, quick, quick-review"` |
| Invalid `deliveryMode` | Not in `("pull-request", "merge-target", "direct-push")` | `"deliveryMode must be one of: pull-request, merge-target, direct-push"` |
| `direct-push` without `targetBranch` | `deliveryMode == "direct-push"` and no `targetBranch` | `"deliveryMode 'direct-push' requires a targetBranch"` |
| `direct-push` on non-Git project | `deliveryMode == "direct-push"` and project path is not a Git repository | `"deliveryMode 'direct-push' requires a valid Git repository"` |
| `skipApprovals` in `quick` / `quick-review` | Ignored or rejected if referencing non-existent approval steps | Normalized cleanly against the selected workflow definition's approval steps |
| Oversized split with `direct-push` | Requirement exceeds `SPLIT_REQUIREMENT_CHARS` | Split runs force `workflowProfile = "full"` and refuse silent `direct-push` unless explicitly confirmed |

### Response (`GET /workflows/{workflow_id}` / `POST /runs`)

Additive fields in the workflow view:

```json
{
  "id": "run-123",
  "workflowId": "quick-fix",
  "workflowProfile": "quick",
  "deliveryMode": "direct-push",
  "branchName": null,
  "targetBranch": "master",
  "pushedCommitSha": "abc123...",
  "integrationSteps": {
    "directPreflight": "PASSED",
    "localTests": "PASSED",
    "directCommit": "PASSED",
    "directPush": "PASSED"
  },
  "telemetry": {
    "workflowProfile": "quick",
    "deliveryMode": "direct-push",
    "totalModelCalls": 1,
    "planningSkipped": true,
    "reviewSkipped": true,
    "durationSeconds": 18.4
  }
}
```

## 2. `POST /projects` and `PUT /projects/{project_id}`

Optional additive fields under `repository`:

```json
{
  "repository": {
    "path": "E:/repos/sample",
    "workspaceMode": "auto",
    "deliveryMode": "pull-request",
    "defaultWorkflowProfile": "full"
  }
}
```

Returned in `GET /projects` and `GET /projects/{project_id}` views so the Dashboard `TaskForm` initializes `deliveryMode` and `workflowProfile` from the selected project's safe defaults.

## 3. Queue View (`GET /queue`)

Additive fields on each queued entry:

```json
{
  "runId": "run-456",
  "taskId": "urgent-fix",
  "projectId": "my-project",
  "lane": "new",
  "priority": "CRITICAL",
  "exclusiveProject": true,
  "reason": "workspace-busy",
  "position": 1
}
```

## 4. Dashboard `TaskForm` Behavior Contract

1. Selecting `Workflow type` updates `Workflow profile` automatically unless manually overridden:
   - `bug-fix` → `quick`
   - `refactoring` → `quick-review`
   - `feature-development` → `full`
2. `Delivery mode` initializes from the selected project's `deliveryMode` default (never auto-switched to `direct-push` by `Workflow type`).
3. When `deliveryMode === "direct-push"`:
   - `targetBranch` is required.
   - A visible warning banner states: changes will be committed and pushed directly to `<targetBranch>` after tests pass (no feature branch, no PR).
4. When `workflowProfile !== "full"`:
   - The `Skip approvals (Spec, Plan, Task)` checkboxes are hidden/disabled because those stages are not part of the workflow.

## 5. Teams Failure Notification Contract (`direct-push` Push Failure)

When `direct-push` creates a local commit on `targetBranch` and `git push` fails (e.g., `ERR_REMOTE_DIVERGED` or `ERR_PROTECTED_BRANCH`):
- Run transitions to `FAILED` (retaining the local commit).
- `send_terminal_teams_report` is invoked with:
  - `run.pushed_commit_sha` (the retained local commit SHA)
  - `run.target_branch`
  - Redacted push error message and recovery action (`git pull --rebase && git push` or `git reset HEAD~1`).
