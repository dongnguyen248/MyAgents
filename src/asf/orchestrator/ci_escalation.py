"""CI_ESCALATED state-machine wiring and PIPELINE_UNKNOWN escalation."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from asf.agents._shared.security import redact_text, sanitize_url
from asf.common.constants.errors import ERR_LLM_INVALID_RESPONSE, BlockedReason
from asf.configuration.platform import RetryPolicySettings
from asf.contracts.models import AgentResult
from asf.orchestrator.blocked import BlockDetails, block_run
from asf.orchestrator.code_loop import FIX_STAGE
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.state_transitions import EscalationSpec, escalate_run, transition
from asf.state_machine import StageGraph, StageInfo, StageKind, Trigger
from asf.state_machine.graph import Edge
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator

CI_ESCALATED_STAGE = "CI_ESCALATED"
_CI_ACTION = "run-pipeline"
_CI_UNKNOWN_CODE = "PIPELINE_UNKNOWN"
_CI_ESCALATED_MESSAGE = "Waiting for operator: CI pipeline result is unknown (cancelled or skipped)"


def ci_escalation_graph(graph: StageGraph, definition: WorkflowDefinition) -> StageGraph:
    """Attach CI_ESCALATED stage and transitions when a CI step or code-loop exists."""
    ci_step = next((step for step in definition.steps if step.action == _CI_ACTION), None)
    has_fix_stage = any(stage.name == FIX_STAGE for stage in graph.stages)
    if ci_step is None and not has_fix_stage:
        return graph
    has_ci_esc = any(stage.name == CI_ESCALATED_STAGE for stage in graph.stages)
    if has_ci_esc and not has_fix_stage:
        raise ValueError("Workflow stages collide with CI escalation stage")
    return _attach_ci_stage(graph, definition, ci_step)


def _ci_stage_edges(
    graph: StageGraph,
    target_step: WorkflowStepDef,
    ci_step: WorkflowStepDef | None,
    flags: tuple[bool, bool],
) -> list[Edge]:
    has_fix_stage, has_ci_esc = flags
    edges = list(graph.edges)
    if not has_ci_esc:
        edges.extend(
            [
                Edge(CI_ESCALATED_STAGE, Trigger.RESUME, target_step.stage),
                Edge(CI_ESCALATED_STAGE, Trigger.CANCEL, "CANCELLED"),
                Edge(CI_ESCALATED_STAGE, Trigger.FAIL, "FAILED"),
            ]
        )
        if ci_step is not None:
            edges.append(Edge(ci_step.stage, Trigger.ESCALATE, CI_ESCALATED_STAGE))
    edges.append(Edge(CI_ESCALATED_STAGE, Trigger.RETRIGGER, target_step.stage))
    if has_fix_stage:
        edges.append(Edge(target_step.stage, Trigger.CI_FIX, FIX_STAGE))
        edges.append(Edge(CI_ESCALATED_STAGE, Trigger.CI_FIX, FIX_STAGE))
    return edges


def _attach_ci_stage(
    graph: StageGraph,
    definition: WorkflowDefinition,
    ci_step: WorkflowStepDef | None,
) -> StageGraph:
    target_step = ci_step or next(
        (step for step in definition.steps if step.agent_type == "test"), None
    )
    if target_step is None:
        return graph
    has_fix_stage = any(stage.name == FIX_STAGE for stage in graph.stages)
    has_ci_esc = any(stage.name == CI_ESCALATED_STAGE for stage in graph.stages)
    stages = (
        graph.stages
        if has_ci_esc
        else (*graph.stages, StageInfo(CI_ESCALATED_STAGE, StageKind.ESCALATED, target_step.id))
    )
    edges = _ci_stage_edges(graph, target_step, ci_step, (has_fix_stage, has_ci_esc))
    return StageGraph(stages, tuple(edges), graph.max_revisions)


def is_pipeline_unknown(step: WorkflowStepDef, result: AgentResult) -> bool:
    """Return True when the CI step failed with PIPELINE_UNKNOWN."""
    if step.action != _CI_ACTION:
        return False
    return any(error.code == _CI_UNKNOWN_CODE for error in result.errors)


def _pipeline_meta(result: AgentResult | None) -> dict[str, str]:
    meta: dict[str, str] = {"reason": _CI_UNKNOWN_CODE}
    if result is None:
        return meta
    err = next((e for e in result.errors if e.code == _CI_UNKNOWN_CODE), None)
    if err is None:
        return meta
    for key in ("pipelineId", "pipelineUrl"):
        val = err.details.get(key)
        if isinstance(val, str) and val:
            meta[key] = sanitize_url(val) if key == "pipelineUrl" else redact_text(val)
    return meta


def escalate_ci(
    engine: Orchestrator,
    run: WorkflowExecution,
    result: AgentResult | None = None,
) -> None:
    """Park the run at CI_ESCALATED and emit WORKFLOW_ESCALATED."""
    escalate_run(
        engine,
        run,
        EscalationSpec(
            reason=_CI_ESCALATED_MESSAGE,
            metadata=_pipeline_meta(result),
            record_handoff=False,
        ),
    )


def maybe_escalate_ci(
    engine: Orchestrator,
    run: WorkflowExecution,
    step: WorkflowStepDef,
    result: AgentResult,
) -> bool:
    """Escalate to CI_ESCALATED when the CI step reports PIPELINE_UNKNOWN."""
    if not is_pipeline_unknown(step, result):
        return False
    escalate_ci(engine, run, result)
    return True


def _maybe_escalate_fix_invalid(
    engine: Orchestrator,
    run: WorkflowExecution,
    result: AgentResult,
) -> bool:
    if (
        run.state.stage != FIX_STAGE
        or not result.errors
        or result.errors[0].code != ERR_LLM_INVALID_RESPONSE
    ):
        return False
    run.errors.extend(error.model_copy(deep=True) for error in result.errors)
    reason = result.errors[0].details.get("reason") if result.errors[0].details else None
    event_reason = "FIX_NO_PROGRESS" if reason == "FIX_NO_PROGRESS" else ERR_LLM_INVALID_RESPONSE
    escalate_run(
        engine,
        run,
        EscalationSpec(
            reason=redact_text(result.errors[0].message),
            metadata={"reason": event_reason},
            record_handoff=False,
        ),
    )
    return True


DEFAULT_TRANSPORT_RETRY_POLICY = RetryPolicySettings(
    max_attempts=3,
    backoff_seconds=5,
    retry_on=["INTEGRATION_UNAVAILABLE"],
)


def compute_retry_delay_seconds(
    policy: RetryPolicySettings,
    retry_attempts: int,
    errors: list[Any],
    *,
    rand_fn: Callable[[int], int] = secrets.randbelow,
) -> float:
    """Exponential backoff with bounded jitter for transport failures."""
    base = min((policy.backoff_seconds or 0) * (2 ** min(retry_attempts - 1, 16)), 3600)
    is_transport = any(getattr(e, "code", None) == "INTEGRATION_UNAVAILABLE" for e in errors)
    jitter = base * (rand_fn(250) / 1000.0) if is_transport else 0.0
    return float(min(base + jitter, 3600.0))


def _maybe_escalate_integration_unavailable(
    engine: Orchestrator,
    run: WorkflowExecution,
    result: AgentResult,
) -> bool:
    if not result.errors or result.errors[0].code != "INTEGRATION_UNAVAILABLE":
        return False
    can_escalate = any(
        e.source == run.state.stage and e.trigger == Trigger.ESCALATE for e in engine._graph.edges
    )
    if not can_escalate:
        return False
    run.errors.extend(error.model_copy(deep=True) for error in result.errors)
    escalate_run(
        engine,
        run,
        EscalationSpec(
            reason=redact_text(result.errors[0].message),
            metadata={"reason": "PROVIDER_UNREACHABLE", "errorCode": "INTEGRATION_UNAVAILABLE"},
            record_handoff=False,
        ),
    )
    return True


def apply_non_success(
    engine: Orchestrator,
    run: WorkflowExecution,
    step: WorkflowStepDef,
    result: AgentResult,
) -> None:
    """Route non-success step results through CI escalation, retry, or failure."""
    if maybe_escalate_ci(engine, run, step, result):
        return
    if result.errors and result.errors[0].code == "RUN_BUDGET_EXCEEDED":
        block_run(
            engine,
            run,
            BlockDetails(
                reason=BlockedReason.BUDGET_EXHAUSTED,
                code="RUN_BUDGET_EXCEEDED",
                message=result.errors[0].message,
                category="WORKFLOW",
            ),
        )
        return
    if engine._retry(run, step, result) or _maybe_escalate_fix_invalid(engine, run, result):
        return
    if _maybe_escalate_integration_unavailable(engine, run, result):
        return
    if result.errors:
        run.errors.extend(error.model_copy(deep=True) for error in result.errors)
        transition(engine._graph, run, Trigger.FAIL)
        return
    engine._fail(run, "AGENT_EXECUTION_FAILED", "Agent did not succeed", "AGENT")
