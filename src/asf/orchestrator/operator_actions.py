"""Operator escalation actions: rewind and structured audit logging."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from asf.agents._shared.security import redact_text
from asf.orchestrator.code_loop import FIX_STAGE, FIX_STEP
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.run_lifecycle import _resumed_payload
from asf.state_machine.machine import RunState, apply
from asf.state_machine.status import kind_of
from asf.state_machine.triggers import StageKind, Trigger

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator

_REWIND_STAGE_MAP = {
    "IMPLEMENTING": "IMPLEMENTING",
    "PLAN": "PLAN_DRAFT",
}
_ARTIFACTS_TO_DROP = {
    "IMPLEMENTING": ("CODE", "TEST_REPORT"),
    "PLAN": ("PLAN", "TASK", "CODE", "TEST_REPORT"),
}
_DEFAULT_EXTRA_FIXES = 2
_MAX_EXTRA_FIXES = 20


@dataclass(frozen=True)
class OperatorAction:
    """Structured operator audit action payload."""

    action: str
    operator: str = "operator"
    reason: str = ""
    params: dict[str, Any] | None = None


@dataclass(frozen=True)
class RewindRequest:
    """Operator request to rewind an escalated run into a new child run."""

    run_id: str
    target_stage: str
    reason: str
    operator: str = "operator"


def record_operator_action(
    engine: Orchestrator,
    run: WorkflowExecution,
    entry: OperatorAction,
) -> None:
    """Emit a structured WORKFLOW_OPERATOR_ACTION audit event on the run."""
    safe_reason = redact_text(entry.reason)
    timestamp = engine._now().isoformat()
    engine._event(
        run,
        "WORKFLOW_OPERATOR_ACTION",
        f"Operator '{entry.operator}' performed {entry.action}: {safe_reason}",
        metadata={
            "operator": entry.operator,
            "timestamp": timestamp,
            "action": entry.action,
            "reason": safe_reason,
            "params": dict(entry.params or {}),
        },
    )


def apply_fix_resume_budget(
    run: WorkflowExecution,
    extra_fixes: int | None,
    *,
    previous_used: int | None = None,
) -> tuple[int, int]:
    """Preserve existing fix attempts and grant extra fix budget on resume."""
    grant = _DEFAULT_EXTRA_FIXES if extra_fixes is None else extra_fixes
    if grant < 1 or grant > _MAX_EXTRA_FIXES:
        raise ValueError(f"extraFixes must be between 1 and {_MAX_EXTRA_FIXES}")
    current_used = (
        previous_used if previous_used is not None else int(run.state.revisions.get(FIX_STEP, 0))
    )
    next_slot = max(current_used + 1, 1)
    run.state = RunState(
        stage=run.state.stage,
        revisions={**run.state.revisions, FIX_STEP: next_slot},
    )
    prev_extra = max(int(run.context.get("_extraFixBudget") or 0), 0)
    run.context["_extraFixBudget"] = prev_extra + grant
    return next_slot, grant


def _apply_resume_stage_budget(
    engine: Orchestrator,
    run: WorkflowExecution,
    prev_fix_used: int,
    extra_fixes: int | None,
) -> dict[str, Any]:
    if run.state.stage != FIX_STAGE:
        return {}
    if engine._code_loop is None or engine._code_loop.max_fixes == 0:
        raise ValueError("A zero Fix budget cannot be resumed")
    if extra_fixes is not None:
        _, granted = apply_fix_resume_budget(run, extra_fixes, previous_used=prev_fix_used)
        return {"extraFixes": granted}
    run.state = RunState(stage=run.state.stage, revisions={**run.state.revisions, FIX_STEP: 1})
    return {}


def apply_resume_budget_and_audit(
    engine: Orchestrator,
    run: WorkflowExecution,
    entry: OperatorAction,
    extra_fixes: int | None,
) -> None:
    """Apply Trigger.RESUME, preserve fix attempts, grant extra budget, and emit audit."""
    prev_fix_used = int(run.state.revisions.get(FIX_STEP, 0))
    run.state = apply(engine._graph, run.state, Trigger.RESUME)
    params = {
        **dict(entry.params or {}),
        **_apply_resume_stage_budget(engine, run, prev_fix_used, extra_fixes),
    }
    run.retry_attempts = 0
    run.recovery_notes.append(entry.reason)
    record_operator_action(
        engine, run, OperatorAction(entry.action, entry.operator, entry.reason, params=params)
    )
    engine._event(
        run,
        "WORKFLOW_RESUMED",
        "Operator resumed an escalated execution",
        metadata={
            "reason": entry.reason,
            "operator": entry.operator,
            "beforeArtifactIds": list(run.artifact_history),
        },
    )


def _validate_rewind_source(engine: Orchestrator, request: RewindRequest) -> str:
    if request.target_stage not in _REWIND_STAGE_MAP:
        allowed = ", ".join(sorted(_REWIND_STAGE_MAP))
        raise ValueError(f"targetStage must be one of: {allowed}")
    if request.run_id in engine._active:
        raise ValueError("A running dispatch cannot be rewound")
    source = engine._load_raw(request.run_id)
    if kind_of(engine._graph, source.state.stage) != StageKind.ESCALATED:
        raise ValueError(
            f"Run '{request.run_id}' is not escalated (stage {source.state.stage}); "
            "only an escalated run can be rewound"
        )
    if source.in_flight is not None:
        raise ValueError("Interrupted dispatch requires explicit recover() before rewind")
    return _REWIND_STAGE_MAP[request.target_stage]


def _prepare_rewound_payload(source: WorkflowExecution, request: RewindRequest) -> dict[str, Any]:
    payload = _resumed_payload(source)
    for art_key in _ARTIFACTS_TO_DROP[request.target_stage]:
        payload["artifacts"].pop(art_key, None)
    safe_reason = redact_text(request.reason.strip())
    ctx = payload["context"]
    ctx.update(
        {
            "parentRunId": source.id,
            "rewindReason": safe_reason,
            "rewindTargetStage": request.target_stage,
        }
    )
    for transient in ("_fixAttempts", "_handoffReport", "_extraFixBudget", "_flakyRerunsUsed"):
        ctx.pop(transient, None)
    return payload


def _build_rewound_run(
    engine: Orchestrator,
    source: WorkflowExecution,
    request: RewindRequest,
    stage: str,
) -> WorkflowExecution:
    new_run_id = engine._new_id()
    if not new_run_id.strip() or new_run_id in engine._runs:
        raise ValueError("Run ID must be nonblank and unique")
    payload = _prepare_rewound_payload(source, request)
    now = engine._now()
    safe_reason = payload["context"]["rewindReason"]
    return WorkflowExecution(
        id=new_run_id,
        task_id=source.task_id,
        project_id=source.project_id,
        state=RunState(stage=stage, revisions={}),
        definition=engine._definition.to_contract(),
        settings=engine._settings(),
        started_at=now,
        updated_at=now,
        recovery_notes=[f"Rewound from run {source.id} to {request.target_stage}: {safe_reason}"],
        **payload,
    )


def _persist_rewound_child(
    engine: Orchestrator,
    source: WorkflowExecution,
    child: WorkflowExecution,
    request: RewindRequest,
) -> None:
    record_operator_action(
        engine,
        child,
        OperatorAction(
            action="rewind",
            operator=request.operator,
            reason=request.reason.strip(),
            params={"parentRunId": source.id, "targetStage": request.target_stage},
        ),
    )
    if engine._store:
        with engine._store.transaction():
            engine._store.create_execution(child)
    engine._runs[child.id] = child


def rewind_escalated_execution(
    engine: Orchestrator,
    request: RewindRequest,
) -> WorkflowExecution:
    """Create a new child run inheriting SPEC (and PLAN for IMPLEMENTING) from an escalated run."""
    cleaned = request.reason.strip()
    if not cleaned:
        raise ValueError("Rewind requires a non-empty reason")
    stage = _validate_rewind_source(engine, request)
    source = engine._load_raw(request.run_id)
    compiled = engine._catalog.for_run_definition(source.definition)
    with engine._bind_workflow(compiled):
        child = _build_rewound_run(engine, deepcopy(source), request, stage)
        _persist_rewound_child(engine, source, child, request)
    with engine._edit(request.run_id) as parent:
        record_operator_action(
            engine,
            parent,
            OperatorAction(
                action="rewind",
                operator=request.operator,
                reason=cleaned,
                params={"childRunId": child.id, "targetStage": request.target_stage},
            ),
        )
    return child.snapshot()
