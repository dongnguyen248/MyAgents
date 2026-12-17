# Contract: Centralized WorkflowExecution State-Transition Gateway

**Module**: `src/asf/orchestrator/state_transitions.py`
**Feature**: `022-workflow-state-transitions`

## Public Interface

1. **`transition(graph: StageGraph, run: WorkflowExecution, trigger: Trigger) -> RunState`**
   - Validates and applies `StageGraph.apply(graph, run.state, trigger)`.
   - Updates `run.state` on success and returns the new `RunState`.
   - Raises `InvalidTransition` on invalid stage/trigger; leaves `run.state` unchanged and emits no event.

2. **`apply_override(graph: StageGraph, run: WorkflowExecution, override: OverrideTransition, *, revisions: Mapping[str, int] | None = None) -> RunState`**
   - Validates the override's source-stage and target-stage preconditions against `graph` and `run.state.stage`.
   - On failure: raises `InvalidTransition` naming the override, source stage, and target stage; leaves `run.state` unchanged and emits no event.
   - On success: writes the new `RunState` to `run.state` and returns it.

3. **`update_revisions(run: WorkflowExecution, updates: Mapping[str, int]) -> RunState`**
   - Updates `run.state.revisions` without changing `run.state.stage` (used by `ai_review.py:368`, `engine.py:890`, `operator_actions.py:88, 110`, etc.).

4. **`restore_state(run: WorkflowExecution, state: RunState) -> None`**
   - Restores a previously captured `RunState` (e.g., `engine.py:506` pre-dispatch rollback).

5. **`escalate_run(engine: Orchestrator, run: WorkflowExecution, spec: EscalationSpec) -> None`**
   - Performs the stage transition (via `Trigger.ESCALATE` or `spec.override` when provided), conditionally calls `record_handoff_report(run, spec.reason)` if `spec.record_handoff` is `True`, and emits `WORKFLOW_ESCALATED` with `spec.metadata`.
   - If the transition raises `InvalidTransition`, neither `record_handoff_report` nor `WORKFLOW_ESCALATED` is executed.
