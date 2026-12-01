# Data Model: 009 — Isolated Run Branches and Full-Run Remote Push

## 1. Typed Fields on `WorkflowExecution` (NOT `run.context`)

`run.context` is caller-supplied at run creation, copied into every `AgentRequest`, and copied into a forked run on resume-from-failed. Therefore, run-lifecycle and git-tracking fields MUST live as typed fields on `WorkflowExecution` (stored inside `executions.payload` JSON in MariaDB / `InMemoryStore` — **no SQL schema migration required**), defaulting to `None` / empty so legacy runs remain readable and caller `context` can never spoof or override them:

| Field on `WorkflowExecution` | Type / Default | Purpose |
| :--- | :--- | :--- |
| `branch_name` | `str \| None = None` | System-assigned shared local/remote branch name `asf/<task-slug>-<run-id>` set at run start; never read from or overridden by `run.context`, and never copied to a resumed run with a new `run_id`. |
| `base_commit_sha` | `str \| None = None` | Remote base branch commit SHA recorded when the run branch is created, used to detect remote base divergence before push. |
| `pushed_commits` | `list[str] = []` | Ordered commit SHAs pushed by this exact `run_id`; used to prove ownership on fast-forward retry of the same run (`Q2`). |
| `last_pushed_commit_sha` | `str \| None = None` | Latest commit SHA pushed to the remote branch, exposed in `run details` (`SC-005`). |
| `pushed_at` | `datetime \| None = None` | UTC timestamp of the push, used to measure the 2-minute CI discovery grace period (`FR-017`). |
| `finished_at` | `datetime \| None = None` | UTC timestamp recorded when the run enters `COMPLETED`, `FAILED`, or `CANCELLED`, used for 7-day retention pruning (`FR-015`). |
| `excluded_files` | `list[dict] = []` | `{path, reason}` (`ignored` or `out_of_scope`) excluded before push; disclosed in `run details` and change request `Verification`/`Risk` (`FR-012`). |
| `change_request` | `dict \| None = None` | Tracks opened change request `{id, url, state}`; `state == "open"` blocks retention pruning. |

## 2. Accumulated ChangeSet Deduplication (`direct` + `remote-only` Push Path)

- `engine.py:_next_item` writes `run.item_results[item_id]` for every item including the final item before returning `False`.
- Therefore, the accumulated `ChangeSet` list is built by iterating `item_id` in `run.task_order` over `run.item_results`, extracting `CODE` artifacts in order (ignoring `run.artifacts["CODE"]` when already present in `run.item_results` to avoid pushing a duplicate commit for the last item). Only if `run.item_results` is empty does the path fall back to `[run.artifacts["CODE"]]`.

## 3. Project Profile Additions (`ProjectProfile.repository` / Platform Config)

| Setting | Default | Scope | Notes |
| :--- | :--- | :--- | :--- |
| `workspaceMode` (new projects) | `"auto"` | Per project | Changed from `"direct"` so new git projects isolate automatically while non-git use direct mode (`FR-001`, `FR-003`). Existing profiles untouched (`FR-002`). |
| `branchRetentionDays` | `7` | Platform / Project | Days after `finished_at` before `FAILED`/`CANCELLED` local branches are pruned (`0` = immediate). Separate from `keepChangesOnFailure` (direct-mode only). |

## 4. Validation Limits (Assumptions)

- **Per-item `ChangeSet` limit**: `50` files (existing `ChangeSet` rule).
- **Full-run accumulated limit**: `200` files total across all passing items.
- **Max text file size**: `1,048,576` bytes (`1 MB`) per file; binary (`\x00`) files rejected.
- **CI discovery grace period**: `120` seconds after `pushed_at`.
