"""Compatibility checks and diff reporting when resuming a FAILED run."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import StageGraph, StageKind, kind_of
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef

_TERMINAL_STAGE_KINDS = frozenset(
    {
        StageKind.FAILED,
        StageKind.COMPLETED,
        StageKind.COMPLETED_WITH_WARNINGS,
        StageKind.CANCELLED,
        StageKind.BLOCKED,
        StageKind.ESCALATED,
    }
)


def _is_live_stage(graph: StageGraph, stage: str) -> bool:
    return not any(s.name == stage for s in graph.stages) or (
        kind_of(graph, stage) not in _TERMINAL_STAGE_KINDS
    )


def _fallback_failed_stage(definition: WorkflowDefinition, run: WorkflowExecution) -> str:
    produced = {artifact.type for artifact in run.artifact_history.values()}
    for step in definition.steps:
        if step.produces and not set(step.produces) <= produced:
            return step.generated_stages()[0]
    return definition.steps[-1].generated_stages()[0]


def failed_stage_of(
    definition: WorkflowDefinition, graph: StageGraph, run: WorkflowExecution
) -> str:
    """Return the stage a FAILED run was in when it failed."""
    for observation in reversed(run.observations):
        event = observation.event
        if event is None or event.event_type not in (
            "WORKFLOW_STARTED",
            "WORKFLOW_STAGE_CHANGED",
        ):
            continue
        stage = event.metadata.get("stage")
        if isinstance(stage, str) and stage != run.state.stage and _is_live_stage(graph, stage):
            return stage
    return _fallback_failed_stage(definition, run)


def _produced_types(source: WorkflowExecution) -> set[str]:
    from_history = {artifact.type for artifact in source.artifact_history.values()}
    return from_history | set(source.artifacts.keys())


def _step_for_stage(definition: WorkflowDefinition, stage: str) -> WorkflowStepDef | None:
    for step in definition.steps:
        if stage in step.generated_stages():
            return step
    return None


def validate_resume_compatibility(
    source: WorkflowExecution,
    definition: WorkflowDefinition,
    graph: StageGraph,
    stage: str,
) -> None:
    """Validate that a FAILED run can safely resume under the current workflow definition."""
    if not any(s.name == stage for s in graph.stages):
        raise ValueError(
            f"Cannot resume: stage '{stage}' no longer exists in the workflow definition; "
            "use 'Run again' to start a fresh run"
        )
    produced = _produced_types(source)
    new_by_id = {step.id: step for step in definition.steps}
    _check_completed_steps(source, new_by_id, produced, stage)
    target_step = _step_for_stage(definition, stage)
    if target_step is None:
        return
    missing = [art for art in target_step.consumes if art not in produced]
    if missing:
        joined = ", ".join(missing)
        raise ValueError(
            f"Cannot resume step '{target_step.id}': missing required artifact(s) {joined}; "
            "use 'Run again' to start a fresh run"
        )


def _check_completed_steps(
    source: WorkflowExecution,
    new_by_id: Mapping[str, WorkflowStepDef],
    produced: set[str],
    failed_stage: str,
) -> None:
    for old_step in source.definition.get("steps", []):
        old_stage = old_step.get("stage", "")
        if failed_stage in (old_stage, f"{old_stage}_REVIEW"):
            break
        old_produces = old_step.get("produces") or []
        was_completed = bool(old_produces) and set(old_produces) <= produced
        if not was_completed:
            continue
        old_id = old_step.get("id", "")
        new_step = new_by_id.get(old_id)
        if new_step is None or new_step.type != old_step.get("type"):
            raise ValueError(
                f"Cannot resume: completed step '{old_id}' changed or was removed; "
                "use 'Run again' to start a fresh run"
            )


def describe_resume_diffs(
    source: WorkflowExecution,
    definition: WorkflowDefinition,
    settings: Mapping[str, Any],
) -> list[str]:
    """Return human-readable differences between the failed run and current config."""
    diffs: list[str] = []
    old_steps = {step.get("id", ""): step for step in source.definition.get("steps", [])}
    for new_step in definition.steps:
        old_step = old_steps.get(new_step.id)
        if old_step is None:
            diffs.append(f"added step '{new_step.id}'")
            continue
        old_timeout = old_step.get("timeout")
        if old_timeout != new_step.timeout:
            diffs.append(f"step '{new_step.id}' timeout: {old_timeout} -> {new_step.timeout}")
    _append_policy_diffs(source.settings, settings, diffs)
    return diffs


def _append_policy_diffs(
    old_settings: Mapping[str, Any],
    new_settings: Mapping[str, Any],
    diffs: list[str],
) -> None:
    for key in ("approvalPolicy", "codeLoop"):
        if old_settings.get(key) != new_settings.get(key):
            diffs.append(f"policy '{key}' updated")
