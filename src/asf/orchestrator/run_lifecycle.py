"""Execution start, failed-run resume, and external event helpers for Orchestrator."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from asf.approval.models import ApprovalPolicy
from asf.approval.service import ApprovalService
from asf.orchestrator.code_loop import _LOOP_STAGES, FIX_STEP, code_steps
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import RunState, StageKind, Trigger, apply, kind_of
from asf.tools.worktree_retention import branch_for_run
from asf.workflow.definition import WorkflowDefinition

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator


@dataclass(frozen=True)
class StartExecutionRequest:
    """Parameters for starting a new workflow execution."""

    task_id: str
    project_id: str
    inputs: Mapping[str, dict[str, Any]] | None = None
    context: Mapping[str, Any] | None = None


def validate_orchestrator_init(
    definition: WorkflowDefinition,
    approvals: ApprovalService | None,
    approval_policy: ApprovalPolicy | None,
    store_and_id: tuple[Any, Any],
) -> ApprovalService | None:
    """Validate approval-step invariants and wire persistent ApprovalService if needed."""
    store, new_id = store_and_id
    if store is not None:
        if approvals is not None:
            raise ValueError("Persistent executions must use the store's approval repository")
        approvals = ApprovalService(store.approvals, id_factory=new_id)
    if any(step.requires_approval for step in definition.steps):
        if approvals is None or approval_policy is None:
            raise ValueError("Approval steps require ApprovalService and ApprovalPolicy")
        if any(len(step.produces) != 1 for step in definition.steps if step.requires_approval):
            raise ValueError("Approval steps must produce exactly one artifact type")
    return approvals


def record_engine_event(
    engine: Orchestrator,
    run_id: str,
    event: tuple[str, str],
    metadata: Mapping[str, Any] | None = None,
) -> None:
    """Append an activity event to a run outside a dispatch."""
    event_type, message = event
    with engine._edit(run_id) as run:
        engine._event(run, event_type, message, metadata=metadata)


def _validate_start_inputs(engine: Orchestrator, req: StartExecutionRequest) -> None:
    engine._now()
    if not req.task_id.strip() or not req.project_id.strip():
        raise ValueError("task_id and project_id must be nonblank")
    if req.inputs is not None and set(req.inputs) - {s.id for s in engine._definition.steps}:
        raise ValueError("Inputs contain an unknown workflow step")
    if engine._code_loop is not None and req.inputs is not None:
        steps = code_steps(engine._definition)
        ref = req.inputs.get(steps["implement"].id, {}).get("ref")
        for step in steps.values():
            if req.inputs.get(step.id, {}).get("ref", ref) != ref:
                raise ValueError("All code steps must use the same base ref")


def _new_execution(
    engine: Orchestrator, req: StartExecutionRequest, run_id: str
) -> WorkflowExecution:
    now = engine._now()
    ctx = req.context
    target_branch = (
        ctx.get("targetBranch")
        if isinstance(ctx, Mapping) and isinstance(ctx.get("targetBranch"), str)
        else None
    )
    return WorkflowExecution(
        id=run_id,
        task_id=req.task_id,
        project_id=req.project_id,
        state=apply(engine._graph, RunState.initial(), Trigger.START),
        inputs=deepcopy(dict(req.inputs or {})),
        context=deepcopy(dict(ctx or {})),
        definition=engine._definition.to_contract(),
        settings=engine._settings(),
        started_at=now,
        updated_at=now,
        branch_name=branch_for_run(req.task_id, run_id),
        target_branch=target_branch,
    )


def start_execution(engine: Orchestrator, req: StartExecutionRequest) -> WorkflowExecution:
    """Create and persist a new WorkflowExecution."""
    _validate_start_inputs(engine, req)
    run_id = engine._new_id()
    if not run_id.strip() or run_id in engine._runs:
        raise ValueError("Run ID must be nonblank and unique")
    run = _new_execution(engine, req, run_id)
    engine._event(run, "WORKFLOW_STARTED", "Workflow execution started")
    if engine._store:
        with engine._store.transaction():
            engine._store.create_execution(run)
    engine._runs[run_id] = run
    return run.snapshot()


def _failed_step_id(definition: WorkflowDefinition, stage: str) -> str | None:
    if stage in _LOOP_STAGES:
        return FIX_STEP
    for step in definition.steps:
        if stage in step.generated_stages():
            return step.id
    return None


def _resumed_notes(source: WorkflowExecution, stage: str, fix_budget_reset: bool) -> list[str]:
    notes = [
        *source.recovery_notes,
        f"Resumed from failed run {source.id}: re-running the step at {stage}",
    ]
    if fix_budget_reset:
        notes.append("Fix budget reset by operator resume: FIX_STEP counter back to 0")
    return notes


def _resumed_payload(source: WorkflowExecution) -> dict[str, Any]:
    return {
        "inputs": deepcopy(source.inputs),
        "context": deepcopy(source.context),
        "artifacts": deepcopy(source.artifacts),
        "results": deepcopy(source.results),
        "errors": deepcopy(source.errors),
        "feedback": deepcopy(source.feedback),
        "integration_steps": dict(source.integration_steps),
        "task_order": list(source.task_order),
        "item_index": source.item_index,
        "item_results": deepcopy(source.item_results),
        "artifact_history": deepcopy(source.artifact_history),
        "observations": deepcopy(source.observations),
        "branch_name": source.branch_name or branch_for_run(source.task_id, source.id),
        "base_commit_sha": source.base_commit_sha,
        "target_branch": source.target_branch,
        "pushed_commit_sha": source.pushed_commit_sha,
        "ci_verified_commit_sha": source.ci_verified_commit_sha,
    }


def _build_resumed_run(
    engine: Orchestrator, source: WorkflowExecution, stage: str, new_run_id: str
) -> WorkflowExecution:
    revisions = dict(source.state.revisions)
    fix_budget_reset = revisions.pop(FIX_STEP, None) is not None
    attempts = dict(source.attempts)
    if (failed_step_id := _failed_step_id(engine._definition, stage)) is not None:
        attempts.pop(failed_step_id, None)
    now = engine._now()
    approval_id = source.approval_id if kind_of(engine._graph, stage) == StageKind.REVIEW else None
    payload = _resumed_payload(source)
    return WorkflowExecution(
        id=new_run_id,
        task_id=source.task_id,
        project_id=source.project_id,
        state=RunState(stage=stage, revisions=revisions),
        attempts=attempts,
        approval_id=approval_id,
        definition=engine._definition.to_contract(),
        settings=engine._settings(),
        started_at=now,
        updated_at=now,
        recovery_notes=_resumed_notes(source, stage, fix_budget_reset),
        **payload,
    )


def _prepare_resumed_run(
    engine: Orchestrator, source: WorkflowExecution, stage: str, new_run_id: str
) -> WorkflowExecution:
    from asf.common.constants.errors import ERR_STATIC_GATE_CONFIG_TAMPER
    from asf.orchestrator.resume_compat import describe_resume_diffs, validate_resume_compatibility

    validate_resume_compatibility(source, engine._definition, engine._graph, stage)
    diffs = describe_resume_diffs(source, engine._definition, engine._settings())
    run = _build_resumed_run(engine, source, stage, new_run_id)
    if any(err.code == ERR_STATIC_GATE_CONFIG_TAMPER for err in source.errors):
        run.artifacts.pop("CODE", None)
        run.context.pop("_staticGatePassed", None)
        run.context.pop("_lastStaticViolations", None)
    if diffs:
        run.recovery_notes.append(f"Definition/policy changes applied: {'; '.join(diffs)}")
    engine._event(
        run,
        "WORKFLOW_RESUMED",
        f"Resumed from failed run {source.id}",
        metadata={
            "beforeArtifactIds": list(run.artifact_history.keys()),
            "definitionDiffs": diffs,
        },
    )
    return run


def resume_failed_execution(engine: Orchestrator, run_id: str) -> WorkflowExecution:
    """Fork a FAILED run into a new execution that re-runs the failed step."""
    if run_id in engine._active:
        raise ValueError("A running dispatch cannot be resumed")
    source = engine._load_raw(run_id)
    if source.state.stage != "FAILED":
        raise ValueError(
            f"Run '{run_id}' has not failed (stage {source.state.stage}); "
            "only a failed run can be resumed",
        )
    if source.in_flight is not None:
        raise ValueError("Interrupted dispatch requires explicit recover() before resume")
    stage = engine._failed_stage(source)
    new_run_id = engine._new_id()
    if not new_run_id.strip() or new_run_id in engine._runs:
        raise ValueError("Run ID must be nonblank and unique")
    run = _prepare_resumed_run(engine, source, stage, new_run_id)
    if engine._store:
        with engine._store.transaction():
            engine._store.create_execution(run)
    engine._runs[new_run_id] = run
    return run.snapshot()
