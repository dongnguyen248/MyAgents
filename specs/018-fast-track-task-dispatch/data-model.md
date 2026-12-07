# Data Model: Fast-Track Task Dispatch & Direct-Branch Delivery

**Feature**: `018-fast-track-task-dispatch`
**Date**: 2026-12-07

## 1. Canonical Domain Constants (`src/asf/common/constants/workflow.py`)

| Constant / Enum | Values | Notes |
|---|---|---|
| `WorkflowProfile` | `"full"`, `"quick"`, `"quick-review"` | Default: `"full"` (backward-compatible) |
| `DeliveryMode` | `"pull-request"`, `"merge-target"`, `"direct-push"` | Default: project profile default, else `"pull-request"` when hosting configured / `"merge-target"` for target-branch local merge |
| `TaskPriority` | `"CRITICAL"`, `"HIGH"`, `"MEDIUM"`, `"LOW"` | Rank map: `CRITICAL=0, HIGH=1, MEDIUM=2, LOW=3` |
| `WORKFLOW_TYPE_DEFAULT_PROFILE` | `{"bug-fix": "quick", "refactoring": "quick-review", "feature-development": "full"}` | Used by Dashboard pre-selection; mirrored in frontend constants |
| `WORKFLOW_ID_BY_PROFILE` | `{"full": "software-development", "quick": "quick-fix", "quick-review": "quick-review"}` | Maps profile to `workflow-definitions/<id>.yaml` |

## 2. Project Profile Extensions (`src/asf/configuration/project.py`)

Additive, optional fields under `repository` (preserving schema backward compatibility per Constitution Principle XI):

| Field | Type | Default | Validation |
|---|---|---|---|
| `repository.deliveryMode` | `Literal["pull-request", "merge-target", "direct-push"]` | `None` (inferred safely) | Must be one of the 3 valid delivery modes if specified |
| `repository.defaultWorkflowProfile` | `Literal["full", "quick", "quick-review"]` | `"full"` | Must be one of the 3 valid profiles if specified |

## 3. Run Context & `WorkflowExecution` Fields (`src/asf/orchestrator/execution.py`)

Additive keys stored in `run.context` (no breaking DB schema migration required; serialized in existing JSON columns):

| Field / Context Key | Type | Default | Purpose |
|---|---|---|---|
| `context.workflowProfile` | `str` | `"full"` | Selected workflow profile (`full`, `quick`, `quick-review`) |
| `context.deliveryMode` | `str` | Resolved default | Mutually exclusive delivery strategy for this run |
| `context.priority` | `str` | `"MEDIUM"` | Task dispatch priority (`CRITICAL`, `HIGH`, `MEDIUM`, `LOW`) |
| `run.branch_name` | `str \| None` | `asf/<task>-<run>` (isolated) or `None` (`direct-push`) | `None` in `direct-push` mode (no feature branch created) |
| `run.integration_steps` | `dict[str, str]` | `{}` | Records `directPreflight`, `directCommit`, `directPush`, `teamsReport`, etc. |
| `run.pushed_commit_sha` | `str \| None` | `None` | Stores local commit SHA even when push fails in `direct-push` (for operator recovery + Teams report) |

## 4. Direct-Push Request & Result (`src/asf/tools/direct_push.py`)

```text
DirectPushRequest (frozen dataclass)
├── repo_path: Path
├── target_branch: str
├── changed_paths: tuple[str, ...]   # Relative paths from verified CODE ChangeSet(s)
├── commit_message: str              # Conventional Commit message (redacted)
└── require_remote: bool = True      # Fail closed if 'origin' missing

DirectPushResult (frozen dataclass)
├── target_branch: str
├── commit_sha: str                  # 40-hex local commit SHA
├── staged_paths: tuple[str, ...]    # Exact files staged and committed
└── pushed: bool                     # True only after remote SHA verification passes
```

Failure states raise `BranchIntegrationError` with:
- `code`: `ERR_DIRTY_WORKTREE`, `ERR_TARGET_NOT_CHECKED_OUT`, `ERR_REMOTE_DIVERGED`, `ERR_PROTECTED_BRANCH`, `ERR_PUSH_TARGET_FAILED`, or `ERR_SECRET_DETECTED`
- `local_merged: bool` / `local_committed: bool`: `True` when commit succeeded locally before push failed
- `pushed_commit_sha`: the 40-hex local commit SHA when committed locally

## 5. Dispatch Queue Entities (`src/asf/api/service/queue.py`)

```text
Admission (frozen dataclass)
├── task_id: str
├── project_id: str
├── lane: str                        # "resume" | "new"
├── priority: str = "MEDIUM"         # "CRITICAL" | "HIGH" | "MEDIUM" | "LOW"
├── exclusive_project: bool = False  # True for direct workspace or direct-push
├── reason: str = "capacity"
├── agent_type: str | None = None
└── note: str | None = None

QueueEntry (frozen dataclass)
├── ... (all Admission fields + run_id, enqueued_at, sequence, pushed_again)
└── sort_key -> (lane_rank, priority_rank, sequence)
```

## 6. State Transitions

### `quick` Workflow (`workflow-definitions/quick-fix.yaml`)
```text
NEW --START--> IMPLEMENTING --COMPLETE--> TESTING --COMPLETE--> [direct-push / merge-target / pull-request] --> COMPLETED
                                            |  ^
                       REQUEST_CHANGES -----+  +-- COMPLETE
                                            v  |
                                       CODE_REWORK --REVISE(within_limit)--> CODE_FIX
                                            |
                                            +--REVISE(limit_reached)--> CODE_FIX_ESCALATED
```

### `quick-review` Workflow (`workflow-definitions/quick-review.yaml`)
```text
NEW --START--> IMPLEMENTING --COMPLETE--> TESTING --COMPLETE--> CODE_REVIEW --COMPLETE--> [delivery] --> COMPLETED
                                            |  ^                     |
                                            |  +-- COMPLETE ---------+ (REQUEST_CHANGES -> CODE_REWORK -> CODE_FIX)
                                            v
                                       CODE_REWORK --REVISE--> CODE_FIX
```

## 7. Telemetry Fields (`FR-017`)

Recorded on run completion / terminal event metadata and workflow report view:
- `workflowProfile`: `"full"` | `"quick"` | `"quick-review"`
- `deliveryMode`: `"pull-request"` | `"merge-target"` | `"direct-push"`
- `totalModelCalls`: integer count across all step results
- `planningSkipped`: boolean (`True` for `quick` and `quick-review`)
- `reviewSkipped`: boolean (`True` for `quick` or when `ReviewAgent` took fast-path)
- `durationSeconds`: total wall-clock seconds from `started_at` to `finished_at`
