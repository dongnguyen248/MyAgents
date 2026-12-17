from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from asf.state_machine.graph import StageGraph
from asf.state_machine.machine import InvalidTransition, RunState, allowed_triggers, apply
from asf.state_machine.triggers import StageKind, Trigger

if TYPE_CHECKING:
    from asf.orchestrator.execution import WorkflowExecution

_WORKFLOW_ESCALATED_EVENT = "WORKFLOW_ESCALATED"
_TERMINAL_KINDS = frozenset(
    {
        StageKind.COMPLETED,
        StageKind.COMPLETED_WITH_WARNINGS,
        StageKind.FAILED,
        StageKind.CANCELLED,
        StageKind.BLOCKED,
    }
)


class OverrideTransition(StrEnum):
    CI_FEEDBACK_ESCALATE = "CI_FEEDBACK_ESCALATE"
    FIX_BUDGET_EXTEND = "FIX_BUDGET_EXTEND"
    FIX_STALLED_ESCALATE = "FIX_STALLED_ESCALATE"
    COMPLETED_DOWNGRADE_TO_WARNINGS = "COMPLETED_DOWNGRADE_TO_WARNINGS"


@dataclass(frozen=True)
class _OverrideRule:
    target_stage: str
    allowed_sources: frozenset[str] = frozenset()
    require_non_terminal: bool = False


_OVERRIDE_RULES: dict[OverrideTransition, _OverrideRule] = {
    OverrideTransition.CI_FEEDBACK_ESCALATE: _OverrideRule(
        target_stage="CI_ESCALATED",
        require_non_terminal=True,
    ),
    OverrideTransition.FIX_BUDGET_EXTEND: _OverrideRule(
        target_stage="CODE_FIX",
        allowed_sources=frozenset({"CODE_FIX_ESCALATED"}),
    ),
    OverrideTransition.FIX_STALLED_ESCALATE: _OverrideRule(
        target_stage="CODE_FIX_ESCALATED",
        require_non_terminal=True,
    ),
    OverrideTransition.COMPLETED_DOWNGRADE_TO_WARNINGS: _OverrideRule(
        target_stage=StageKind.COMPLETED_WITH_WARNINGS.value,
        allowed_sources=frozenset({StageKind.COMPLETED.value}),
    ),
}


@dataclass(frozen=True)
class EscalationSpec:
    reason: str
    metadata: Mapping[str, Any] = field(default_factory=dict)
    record_handoff: bool = False
    override: OverrideTransition | None = None


def transition(
    graph: StageGraph,
    run: WorkflowExecution,
    trigger: str | Trigger,
) -> RunState:
    next_state = apply(graph, run.state, trigger)
    run.state = next_state
    return next_state


def _validate_override(
    graph: StageGraph,
    current_stage: str,
    override: OverrideTransition,
) -> _OverrideRule:
    rule = _OVERRIDE_RULES[override]
    kinds_by_name = {info.name: info.kind for info in graph.stages}
    source_kind = kinds_by_name.get(current_stage)
    target_present = rule.target_stage in kinds_by_name
    source_valid = source_kind is not None and (
        (rule.require_non_terminal and source_kind not in _TERMINAL_KINDS)
        or (current_stage in rule.allowed_sources)
    )
    if target_present and source_valid:
        return rule
    raise InvalidTransition(
        stage=current_stage,
        trigger=override.value,
        allowed=allowed_triggers(graph, current_stage),
        target_stage=rule.target_stage,
    )


def apply_override(
    graph: StageGraph,
    run: WorkflowExecution,
    override: OverrideTransition,
    *,
    revisions: Mapping[str, int] | None = None,
) -> RunState:
    rule = _validate_override(graph, run.state.stage, override)
    next_revisions = dict(revisions) if revisions is not None else dict(run.state.revisions)
    next_state = RunState(stage=rule.target_stage, revisions=next_revisions)
    run.state = next_state
    return next_state


def update_revisions(
    run: WorkflowExecution,
    updates: Mapping[str, int],
) -> RunState:
    next_state = RunState(
        stage=run.state.stage,
        revisions={**run.state.revisions, **updates},
    )
    run.state = next_state
    return next_state


def set_revisions(
    run: WorkflowExecution,
    revisions: Mapping[str, int],
) -> RunState:
    next_state = RunState(stage=run.state.stage, revisions=dict(revisions))
    run.state = next_state
    return next_state


def restore_state(run: WorkflowExecution, state: RunState) -> None:
    run.state = state


def escalate_run(
    engine: Any,
    run: WorkflowExecution,
    spec: EscalationSpec,
) -> RunState:
    from asf.orchestrator.handoff_report import record_handoff_report

    if spec.override is not None:
        next_state = apply_override(engine._graph, run, spec.override)
    else:
        next_state = transition(engine._graph, run, Trigger.ESCALATE)
    if spec.record_handoff:
        record_handoff_report(run, spec.reason)
    engine._event(
        run,
        _WORKFLOW_ESCALATED_EVENT,
        spec.reason,
        metadata=dict(spec.metadata),
    )
    return next_state
