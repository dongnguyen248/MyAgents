# Implementation Plan: Fast-Track Task Dispatch & Direct-Branch Delivery

**Branch**: `018-fast-track-task-dispatch` | **Date**: 2026-12-07 | **Spec**: [spec.md](./spec.md)
**Input**: Feature specification from `/specs/018-fast-track-task-dispatch/spec.md`

## Summary

Enable small tasks to bypass upfront planning stages (`spec -> plan -> task`) via two new workflow profiles (`quick` and `quick-review`) alongside `full`, introduce three mutually exclusive delivery modes (`pull-request`, `merge-target`, `direct-push`) including safe commit-and-push directly on the selected target branch without creating a feature branch, fix the existing `await-merge` branch-name mismatch and post-merge integration collision, and upgrade the dispatch queue with priority ordering and per-project direct-workspace serialization.

Technical approach:
1. Extract a `WorkflowCatalog` collaborator so `Orchestrator` resolves `(WorkflowDefinition, StageGraph)` per `(workflowProfile, deliveryMode)` combination — including `ci`/`merge` steps for `pull-request` delivery and omitting them for `merge-target`/`direct-push` — while keeping `resume_compat` and default `software-development` behavior 100% backward-compatible.
2. Generalize `code_loop.py` to support `implement -> test` (`quick`) and `implement -> test -> review` (`quick-review`, unlocking `ReviewAgent._skipped_review` on first pass) in addition to `implement -> review -> test` (`full`).
3. Deterministically pre-seed lightweight synthetic `SPEC`/`PLAN`/`TASK` artifacts (`fast_track.py`, 0 LLM calls) for `quick`/`quick-review` runs, preserving contracted single-shot agent boundaries and artifact traceability.
4. Add `src/asf/tools/direct_push.py` implementing fail-closed pre-flight (exact branch check, clean tree, remote alignment), exact-path staging (`git add -- <paths>`), secret scanning, non-force push with remote SHA verification, local-commit retention + Teams notification on push failure, and `RunJournal` revert on pre-commit failure/cancellation.
5. Upgrade `RunQueue` (`src/asf/api/service/queue.py`) with `(lane_rank, priority_rank, sequence)` sorting and per-project exclusivity for `direct`/`direct-push` runs, and expose profile + delivery controls in the Dashboard `TaskForm`.

## Technical Context

**Language/Version**: Python 3.11+ (backend `src/asf/`), TypeScript 5 / React 18 / Vite (dashboard `apps/dashboard/`)
**Primary Dependencies**: FastAPI, Pydantic v2, PyYAML, MariaDB connector (optional persistent store), React + Vite (dashboard) — **0 new third-party dependencies**
**Storage**: MariaDB (`WorkflowExecution` JSON columns) and in-memory store for tests; local filesystem for `RunJournal`, `GitWorktreeWorkspace`, and YAML workflow/project profiles
**Testing**: `pytest` (unit, integration, golden, contract), `vitest` (dashboard)
**Target Platform**: Windows and Linux local/server execution with Git on `PATH`
**Project Type**: Web service + orchestrator backend (`src/asf/`) + SPA dashboard (`apps/dashboard/`)
**Performance Goals**: 0 planning LLM calls in `quick`/`quick-review` (SC-001); >=50% cycle-time reduction for 1-file small tasks in `quick` + `direct-push` (SC-002); <50ms deterministic pre-flight & synthetic artifact generation
**Constraints**: Strict mypy on `asf.orchestrator.*`, `asf.state_machine.*`, `asf.approval.*`; code-structure ratchet (<=30 code lines/fn, <=4 params, <=500 lines/file, <=300 lines/class); fail-closed Git/security checks; full `resume_compat` backward compatibility
**Scale/Scope**: 3 workflow definitions (`software-development.yaml`, `quick-fix.yaml`, `quick-review.yaml`), 3 delivery modes, ~15 focused Python modules + 4 Dashboard TS/TSX files

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Pre-Design Status | Post-Design Status | Verification Notes |
|---|---|---|---|
| **I. Code Structure & Readability** | PASS | PASS | New logic extracted into dedicated small collaborators (`workflow_catalog.py`, `fast_track.py`, `direct_push.py`, `constants/workflow.py`) so `engine.py`, `branch_integration.py`, and `queue.py` do not grow past limits. All new functions <=30 lines, <=4 params (dataclasses for multi-arg calls). |
| **II. Security First** | PASS | PASS | Fail-closed pre-flight (wrong branch, dirty tree, diverged remote, missing remote, non-Git repo). `scan_secrets` + `check_denied_paths` enforced before commit/push. `redact_text` applied to all git errors and Teams payloads. Never `git add -A`, never `--force` push, never auto-checkout. |
| **III. Verification Gates** | PASS | PASS | All Python gates (`ruff`, `mypy`, `bandit`, `pytest`, `check_code_structure`), `gitleaks`, and Dashboard gates (`build`, `test`, `lint`, `format:check`) scheduled in `quickstart.md` and `tasks.md`. |
| **IV. Git & PR Discipline** | PASS | PASS | Direct-push commits stage only explicit `ChangeSet` paths via `git add -- <paths>` and use Conventional Commit format. |
| **V. No Hardcoding & Shared Constants** | PASS | PASS | All workflow profiles, delivery modes, priority ranks, and workflow-type mappings live in `src/asf/common/constants/workflow.py` and mirrored in `apps/dashboard/src/constants/workflow.ts`. Error codes live in `src/asf/common/constants/errors.py`. |
| **VI. Deterministic-First ($0 > $0.01)** | PASS | PASS | Synthetic `SPEC`/`PLAN`/`TASK` generation, pre-flight Git checks, syntax gate, static gate, and `quick-review` fast-path skip are 100% deterministic ($0). |
| **VII. Single-Shot Contracted Agents** | PASS | PASS | `ImplementAgent`, `FixAgent`, `TestAgent`, `ReviewAgent` remain single-shot with typed contracts and bounded fix budgets. |
| **VIII. Offline & Human-Gated Self-Improvement** | PASS | PASS | Feature does not self-modify prompts or config at runtime. |
| **IX. Dependency Minimalism** | PASS | PASS | Zero new Python or npm dependencies added. |
| **X. Test-First & Measurable Telemetry** | PASS | PASS | Every FR/SC maps to unit/integration tests; telemetry records `workflowProfile`, `deliveryMode`, `totalModelCalls`, `planningSkipped`, `reviewSkipped`, `durationSeconds`. |
| **XI. Backward Compatibility & Resume Safety** | PASS | PASS | All new API/project/context fields are optional with safe defaults (`full`, isolated branch). `WorkflowCatalog` validates each run against its own recorded `run.definition["id"]`, preserving `resume_compat`. |

## Project Structure

### Documentation (this feature)

```text
specs/018-fast-track-task-dispatch/
├── plan.md                              # This file (/speckit-plan output)
├── research.md                          # Phase 0 design decisions
├── data-model.md                        # Phase 1 entities, state graphs, telemetry
├── quickstart.md                        # Phase 1 runnable validation scenarios
├── contracts/
│   └── task-dispatch-contract.md        # Phase 1 API, UI & Teams contracts
├── checklists/
│   └── requirements.md                  # Spec quality checklist (16/16 pass)
└── tasks.md                             # Phase 2 output (/speckit-tasks - NOT created here)
```

### Source Code (repository root)

```text
workflow-definitions/
├── software-development.yaml            # Existing full workflow (unchanged)
├── quick-fix.yaml                       # NEW: quick profile (implement -> test)
└── quick-review.yaml                    # NEW: quick-review profile (implement -> test -> review)

src/asf/
├── common/constants/
│   ├── workflow.py                      # NEW: WorkflowProfile, DeliveryMode, PriorityRank, mappings
│   └── errors.py                        # Add ERR_SECRET_DETECTED / ERR_NO_CHANGES if needed
├── configuration/
│   └── project.py                       # Add delivery_mode_of(), default_workflow_profile_of()
├── integrations/
│   ├── hosting/
│   │   └── actions.py                   # FIX P0: await_merge uses _branch_name(request)
│   └── teams/
│       └── report_notifier.py           # Include retained commit SHA & recovery hint on direct-push failure
├── tools/
│   ├── direct_push.py                   # NEW: direct_push_preflight, direct_commit_and_push
│   ├── branch_integration.py            # Reuse _verify_pushed_sha, _fetch_and_check_origin, target_branch_lock
│   └── local.py                         # Support per-run direct override for direct-push runs
├── orchestrator/
│   ├── workflow_catalog.py              # NEW: WorkflowCatalog (workflow_id -> definition, graph)
│   ├── fast_track.py                    # NEW: deterministic synthetic SPEC/PLAN/TASK generator
│   ├── code_loop.py                     # Support implement->test and implement->test->review shapes
│   ├── engine.py                        # Resolve definition/graph via catalog; attach pre-seeded artifacts
│   ├── run_lifecycle.py                 # Profile selection, branch_name=None for direct-push, synthetic seed
│   ├── ci_push_state.py                 # Mutually exclusive delivery dispatch + direct-push + Teams alert
│   ├── quality_routing.py               # Support test-pass -> review in quick-review vs COMPLETED in quick
│   └── run_report.py                    # Emit workflowProfile, deliveryMode, skip/call telemetry
├── agents/
│   ├── implement/agent.py               # Allow empty expectedFiles in quick/quick-review profiles
│   └── fix/agent.py                     # Allow empty expectedFiles in quick/quick-review profiles
└── api/
    ├── demo.py                          # Load all workflow-definitions/*.yaml into Orchestrator catalog
    └── service/
        ├── commands.py                  # Validate workflowProfile & deliveryMode; direct-push preflight
        ├── queue.py                     # Priority sorting + exclusive_project serialization in _claim_locked
        └── queries.py                   # Expose workflowProfile, deliveryMode, priority, telemetry in views

apps/dashboard/src/
├── constants/
│   └── workflow.ts                      # NEW: canonical workflow profiles, delivery modes, type->profile map
├── types/
│   ├── task.ts                          # Add workflowProfile, deliveryMode to StartRunInput / Workflow views
│   └── project.ts                       # Add deliveryMode, defaultWorkflowProfile to Project
└── components/
    ├── projects/
    │   └── ProjectForm.tsx              # Optional project deliveryMode & defaultWorkflowProfile defaults
    └── tasks/
        └── TaskForm.tsx                 # Profile/delivery pickers, type->profile auto-select, direct-push banner

tests/
├── unit/
│   ├── test_hosting_actions.py          # P0: await_merge branch matching
│   ├── test_workflow_catalog.py         # NEW: catalog resolution + resume_compat
│   ├── test_fast_track.py               # NEW: synthetic artifacts + quick/quick-review code_loop
│   ├── test_direct_push.py              # NEW: pre-flight, exact staging, secret block, fail-closed
│   └── test_run_queue.py                # Priority ordering + exclusive_project gating
└── integration/
    ├── test_ci_push_state.py            # P0: deliveryMode mutual exclusivity
    ├── test_quick_workflow.py           # NEW: end-to-end quick & quick-review runs (0 planning calls)
    ├── test_direct_push.py              # NEW: end-to-end bare-remote push, revert, push-fail + Teams alert
    └── test_direct_concurrency.py       # NEW: same-project direct serialization vs cross-project parallelism
```

**Structure Decision**: Retain the existing Python monorepo (`src/asf/` + `tests/` + `workflow-definitions/`) and React dashboard (`apps/dashboard/`). All new logic is decomposed into focused modules (`workflow_catalog.py`, `fast_track.py`, `direct_push.py`, `constants/workflow.py`) to strictly comply with the 30-line function and 500-line file limits.

## Complexity Tracking

No Constitution violations require justification. All 11 principles pass pre- and post-design without waivers.
