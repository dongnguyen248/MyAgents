# Research: WorkflowExecution State Transitions

**Feature**: `022-workflow-state-transitions` | **Date**: 2026-12-17

## 1. Centralizing All `WorkflowExecution.state` Writes

- **Decision**: Introduce a single centralized transition module `src/asf/orchestrator/state_transitions.py` (or `src/asf/state_machine/transitions.py`—placed in `orchestrator` so it can coordinate `StageGraph`, `WorkflowExecution`, `OverrideTransition`, and escalation without creating import cycles with `state_machine`). All writes to `WorkflowExecution.state` across the 16 current write sites (`14` in `orchestrator/` + `api/service/escalation_ops.py` + `orchestrator/preflight_port.py`) will route through this module's functions:
  - `transition(graph, run, trigger)` for standard `StageGraph.apply()` transitions
  - `apply_override(graph, run, override, ...)` for the 4 named overrides
  - `set_revisions(run, revisions)` / `update_revisions(run, updates)` for revision-only updates
  - `restore_state(run, state)` for atomic rollback/restore (e.g. `engine.py:506` `claimed.state = pre_dispatch.state`)
  - `escalate_run(...)` for shared escalation transition + `WORKFLOW_ESCALATED` emission + optional `record_handoff_report`
- **Rationale**: Keeps `asf.state_machine` pure and dependency-free (`StageGraph`, `RunState`, `apply`, `Trigger`) while giving the orchestrator and API service layer one audited write boundary.
- **Alternatives considered**:
  - Adding `WorkflowExecution` mutation into `src/asf/state_machine/machine.py`: rejected because `state_machine` currently has no dependency on `WorkflowExecution` or `handoff_report` and adding it would couple pure state-machine logic to orchestrator models.

## 2. AST Guard Against Direct `.state =` Mutations

- **Decision**: Add an AST-based test in `tests/unit/test_state_write_guard.py` scanning all `.py` files under `src/asf/` (excluding the single centralized transition module and `WorkflowExecution` model definition if applicable). The AST visitor flags:
  - Any `ast.Assign` / `ast.AnnAssign` / `ast.AugAssign` whose target is an `ast.Attribute` with `attr == "state"` on a `WorkflowExecution`-typed or run-named object (excluding unrelated domain objects like `change_request.state` if any—actually `change_request.state` in `actions.py:155,157` is a read comparison `==`, not a write!). Let's verify in `src/asf/` whether any non-`WorkflowExecution` class has a `.state =` write so the AST rule has zero false positives.
  - Any `ast.Call` to `setattr(..., "state", ...)` outside the centralized module.
- **Rationale**: AST inspection catches `run.state = ...`, `edited.state = ...`, `ctx.run.state = ...`, `claimed.state = ...`, and `setattr(run, "state", ...)` regardless of variable naming or formatting.
- **Alternatives considered**:
  - Regex/string search for `run.state =`: rejected by user clarification Q1 because it misses `edited.state`, `ctx.run.state`, `claimed.state`, and `setattr(run, "state", ...)`.

## 3. Named Override Transitions & Preconditions

- **Decision**: Define an `OverrideName` enum (in `src/asf/common/constants/state.py` or `state_transitions.py`) for the 4 overrides:
  1. `CI_FEEDBACK_ESCALATE` (`ci_feedback.py:138`):
     - Precondition: `run.state.stage` is non-terminal AND `CI_ESCALATED` exists in `graph.stages`.
     - Target: `CI_ESCALATED` (revisions preserved).
  2. `FIX_BUDGET_EXTEND` (`fix_budget.py:205`):
     - Precondition: `run.state.stage == "CODE_FIX_ESCALATED"` (verified from `engine.py:867-868` where `apply(REVISE)` has already moved to `CODE_FIX_ESCALATED` before calling `handle_fix_budget_exhausted`) AND `CODE_FIX` exists in `graph.stages`.
     - Target: `CODE_FIX` with `revisions[CODE_FIX] = next_used`.
  3. `FIX_STALLED_ESCALATE` (`fix_budget.py:250`):
     - Precondition: `run.state.stage` is non-terminal AND `CODE_FIX_ESCALATED` exists in `graph.stages`.
     - Target: `CODE_FIX_ESCALATED` (revisions preserved).
  4. `COMPLETED_DOWNGRADE_TO_WARNINGS` (`ci_push_state.py:507`):
     - Precondition: `run.state.stage == "COMPLETED"` AND `COMPLETED_WITH_WARNINGS` exists in `graph.stages`.
     - Target: `COMPLETED_WITH_WARNINGS` (revisions preserved).
- **Rationale**: Preserves `StageGraph` and `resume_compat` 100%, enforces fail-closed `InvalidTransition` when preconditions fail, and covers every source stage permitted by current code.

## 4. `InvalidTransition` Error Contract & Catch-Site Audit

- **Decision**: Extend/format `InvalidTransition` (or construct it with descriptive trigger/override name, source stage, and target stage) so any rejected transition or failed override precondition raises `InvalidTransition` before mutating `run.state` or emitting any event.
- **Audit of existing `except InvalidTransition` / `suppress(InvalidTransition)` sites**:
  - `src/asf/api/demo_selftest.py:85`: catches `InvalidTransition` on `engine.tick` for terminal run self-test — does not call overrides.
  - `src/asf/api/service/commands.py:631`: catches `InvalidTransition` in operator command dispatch and converts to API error — does not swallow silently.
  - `src/asf/api/service/escalation_ops.py:426`: catches `InvalidTransition` when `CI_FIX` trigger is invalid and surfaces error — does not swallow silently.
  - `src/asf/orchestrator/preflight_port.py:330`: uses `with suppress(InvalidTransition):` around `apply(ESCALATE)` on an un-dispatched run — does not call overrides, and `WORKFLOW_ESCALATED` event is still emitted as intended.
