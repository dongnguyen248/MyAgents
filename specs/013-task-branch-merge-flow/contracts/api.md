# Interface Contracts: 013-task-branch-merge-flow

## 1. `GET /projects/{project_id}/branches`

**200 OK** (Git repo):
```json
{
  "projectId": "myagent",
  "isGitRepo": true,
  "branches": ["012-conversational-prompt-style", "master"],
  "currentBranch": "012-conversational-prompt-style"
}
```

**200 OK** (Detached HEAD):
```json
{
  "projectId": "myagent",
  "isGitRepo": true,
  "branches": ["master"],
  "currentBranch": null
}
```

**200 OK** (Non-Git project):
```json
{
  "projectId": "demo",
  "isGitRepo": false,
  "branches": [],
  "currentBranch": null
}
```

**404 Not Found**: Project ID does not exist.

## 2. `POST /runs` & `POST /runs/bulk` Payload Extension

Dashboard sends `targetBranch` when selected:
```json
{
  "taskId": "calculator-module",
  "projectId": "myagent",
  "inputs": {
    "spec": { "requirement": "..." },
    "implement": { "ref": "master" }
  },
  "context": {
    "targetBranch": "master"
  }
}
```
Validation: if `targetBranch` is supplied for a Git-backed project and does not exist in `refs/heads/*`, fail closed without falling back to `main`.

## 3. Workflow View Extensions (`GET /workflows/{run_id}`)

Additional fields on `Workflow`:
- `status`: `"COMPLETED" | "COMPLETED_WITH_WARNINGS" | "FAILED" | "BLOCKED" | "CANCELLED" | ...`
- `targetBranch?: string | null`
- `branchName?: string | null`
- `pushedCommitSha?: string | null`
- `ciVerifiedCommitSha?: string | null`
- `teamsReportStatus?: "PENDING" | "SENT" | "FAILED" | "SKIPPED" | null`
- `integrationSteps?: Record<string, "pending" | "running" | "passed" | "failed" | "skipped">`

## 4. Teams Report Payload (`What / Why / How / Risk`)

Includes:
- `What`: task/run summary and `finalStatus`
- `Why`: completion or failure/partial-state explanation (e.g. `PUSH_TARGET_FAILED` noting local merge unpushed)
- `How`: `workingBranch`, `targetBranch`, `commitSha`, and `integrationSteps` outcomes
- `Risk`: remaining risks / operator recovery action (all secrets and local filesystem paths stripped/redacted)
