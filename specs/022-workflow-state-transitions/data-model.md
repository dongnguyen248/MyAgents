# Data Model: WorkflowExecution State Transitions

**Feature**: `022-workflow-state-transitions` | **Date**: 2026-12-17

## Entities

### 1. `OverrideTransition` (Named Override Enum)
Represents the 4 explicitly declared exceptions to `StageGraph.apply()`:
- `CI_FEEDBACK_ESCALATE`: `non-terminal -> CI_ESCALATED` (requires `CI_ESCALATED` in `graph.stages`; preserves revisions).
- `FIX_BUDGET_EXTEND`: `CODE_FIX_ESCALATED -> CODE_FIX` (requires `CODE_FIX` in `graph.stages`; updates `revisions[CODE_FIX] = used + 1`).
- `FIX_STALLED_ESCALATE`: `non-terminal -> CODE_FIX_ESCALATED` (requires `CODE_FIX_ESCALATED` in `graph.stages`; preserves revisions).
- `COMPLETED_DOWNGRADE_TO_WARNINGS`: `COMPLETED -> COMPLETED_WITH_WARNINGS` (requires `COMPLETED_WITH_WARNINGS` in `graph.stages`; preserves revisions).

### 2. `EscalationSpec` (Per-Path Escalation Descriptor)
Captures the parameters of an escalation transition without changing per-path behavior:
- `reason`: `str` (redacted event message)
- `metadata`: `Mapping[str, Any]` (`WORKFLOW_ESCALATED` event metadata)
- `record_handoff`: `bool` (explicitly `True` or `False` per the Escalation Path Matrix in `spec.md`)
- `override`: `OverrideTransition | None` (optional override when `Trigger.ESCALATE` is not used directly)

### 3. Unchanged Existing Entities
- `WorkflowExecution` (`run.state: RunState`) — schema unchanged (`resume_compat` preserved).
- `StageGraph` (`stages`, `edges`, `max_revisions`) — unchanged.
- `Artifact` and `AgentRequest` — out of scope, untouched.
