# Contracts: Hosting & Run Push Interface (009)

## 1. `HostingProvider` Extensions (`src/asf/integrations/hosting/ports.py`)

- `verify_access(self, *, worktree: Path | None = None, remote_url: str | None = None) -> None`: Pre-flight check verifying BOTH REST API access AND real git-over-HTTP write capability (e.g., `git push --dry-run` when a local git repository is present); fails closed on missing/insufficient scopes or untrusted self-signed TLS certificates (`HostingError`, non-retryable).
- `push_branch(self, *, worktree: Path, remote_url: str, branch: str, base_branch: str) -> PushResult`: Pushes the local isolated worktree branch to `remote_url` via `git push` (never `--force`) using transient `GIT_ASKPASS` (`.cmd` on Windows / `.sh` on POSIX) + `ASF_GIT_ASKPASS_TOKEN` env var; redacts any output via `redact_text`.
- `push_changeset(self, *, branch: str, base_branch: str, changes: ChangeSet, message: str) -> PushResult`: Official second path used for git+`direct` and `remote-only` runs (called sequentially per deduplicated passing item in `run.task_order`).
- `pipeline_status(self, *, branch: str, commit_sha: str | None = None) -> PipelineRef | None`: When `commit_sha` is provided, queries pipelines/check-runs strictly for that commit SHA (newest pipeline wins).
- `remote_branch_head(self, *, branch: str) -> str | None`: Returns the current remote head SHA for `branch` (or `None` if missing) to verify base divergence and run-owned fast-forward retry.

## 2. CI Step Error Code Routing (`run-pipeline` -> Engine Stage)

| Error / Outcome Code | Retryable | Destination Stage / State | Notes |
| :--- | :--- | :--- | :--- |
| `PIPELINE_RUNNING` | Yes (`retryPolicy`) | Retry until `maxAttempts`, then `FAILED` (`Trigger.FAIL`) | Feature `010` will later route CI timeout to `CI_ESCALATED` (`blocked`). |
| `PIPELINE_PENDING_CREATION` | Yes (`retryPolicy`, <=120s from `pushedAt`) | After 120s grace -> `SUCCESS` (no CI configured) | Temporary 009 behavior; Feature `010` will enforce fail-closed unless opted in. |
| `PIPELINE_FAILED` | No | `FAILED` (`Trigger.FAIL`) | Remote CI failed on pushed commit head. |
| `PIPELINE_UNKNOWN` | No | `CI_ESCALATED` (`Trigger.ESCALATE` -> `ESCALATED` / `WAITING`) | Covers `canceled` / `skipped` / `UNKNOWN`; resumable via `Trigger.RESUME` -> `ci` or `Trigger.CANCEL`. Never `approve-anyway`. |
| `HOSTING_CONFIG` | No | `FAILED` (`Trigger.FAIL`) | Bad URL, missing token, or invalid hosting config. |
| `HOSTING_ERROR` | Depends (`error.retryable`) | Retry transient 5xx/429; non-retryable or exhausted -> `FAILED` (`Trigger.FAIL`) | Includes untrusted TLS / permission errors. |
| `VALIDATION_FAILED` | No | `FAILED` (`Trigger.FAIL`) | Invalid CODE, secret/binary/oversized pre-push hit, base divergence, or unrelated branch collision. |

## 3. `GitWorktreeWorkspace` Branch Naming & Retention (`src/asf/tools/worktree.py`)

- `branch_for_run(task_id: str, run_id: str) -> str`: Deterministic shared branch name `asf/<task-slug>-<run-id>` (`<=120` chars).
- `sweep_expired(self, projects, run_store, now, retention_days: int) -> list[str]`: Prunes `FAILED`/`CANCELLED` branches older than `retention_days` from `finishedAt`, skipping runs at `CI_ESCALATED` or with `changeRequest.state == "open"`.

## 4. Run Details & Escalation Contract (`queries.py`, `escalation_ops.py`)

- Run detail responses include: `branchName`, `lastPushedCommitSha`, `changeRequestUrl`, `excludedFiles` (`[{path, reason}]`), and `testDecisions` (`[{operator, reason, itemId}]`).
- `CI_ESCALATED` permits only `resume` (re-check CI) and `cancel`; `approve_escalated_run` is rejected (`requires_approval == False`), and `EscalatedPanel.tsx` hides `Approve anyway` and guidance inputs.
