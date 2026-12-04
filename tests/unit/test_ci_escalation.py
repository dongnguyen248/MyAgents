from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from itertools import count
from typing import Any

import pytest

from asf.agents.base import AgentRuntime
from asf.approval.models import ApprovalPolicy
from asf.approval.service import ApprovalService
from asf.configuration.platform import RetryPolicySettings
from asf.contracts.models import (
    AgentMetadata,
    AgentResult,
    Artifact,
    PlatformError,
    RunMetrics,
)
from asf.models.fake import ScriptedModelGateway
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.ci_escalation import CI_ESCALATED_STAGE, ci_escalation_graph
from asf.orchestrator.code_loop import FIX_STEP
from asf.state_machine import RunState, StageKind, Trigger, allowed_triggers, apply
from asf.state_machine.graph import build_graph
from asf.state_machine.status import run_status
from asf.storage.memory import InMemoryApprovalRepository
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.unit.test_agent_base import DummyAgent
from tests.unit.test_orchestrator import NOW

_METRICS = RunMetrics(duration_seconds=0.0, revision_count=0, attempt=1)


def _ci_definition() -> WorkflowDefinition:
    return WorkflowDefinition(
        id="ci-wf",
        name="CI Workflow",
        version="1",
        steps=[
            WorkflowStepDef(
                id="implement",
                name="Implement",
                type="AGENT",
                stage="IMPLEMENT",
                agent_type="implement",
                requires_approval=False,
                produces=["CODE"],
            ),
            WorkflowStepDef(
                id="ci",
                name="CI",
                type="INTEGRATION",
                stage="CI",
                action="run-pipeline",
                requires_approval=False,
                consumes=["CODE"],
                produces=[],
            ),
        ],
    )


def _make_ci_engine(
    handler: Callable[[Any], AgentResult],
    *,
    definition: WorkflowDefinition | None = None,
    extra_actions: dict[str, Callable[[Any], AgentResult]] | None = None,
    clock: Callable[[], Any] | None = None,
) -> Orchestrator:
    ids = count(1)
    now_fn = clock or (lambda: NOW)
    runtime = AgentRuntime(
        models=ScriptedModelGateway([]),
        clock=now_fn,
        new_id=lambda: f"id-{next(ids)}",
    )

    def _produce(request: Any) -> tuple[dict[str, Any], list[Artifact]]:
        return (
            {"summary": "done"},
            [
                Artifact(
                    id=f"art-{next(ids)}",
                    type="CODE",
                    name="code",
                    version="1",
                    content={"text": "code"},
                    created_by="agent-implement",
                    created_at=NOW,
                )
            ],
        )

    registry = AgentRegistry()
    registry.register(
        DummyAgent(
            runtime,
            metadata=AgentMetadata(
                id="agent-implement",
                name="implement",
                type="implement",
                version="1",
                status="IDLE",
            ),
            run_behavior=_produce,
        )
    )
    approvals = ApprovalService(InMemoryApprovalRepository(), id_factory=runtime.new_id)
    actions = {"run-pipeline": handler, **(extra_actions or {})}
    return Orchestrator(
        definition or _ci_definition(),
        registry,
        clock=now_fn,
        new_id=runtime.new_id,
        approvals=approvals,
        approval_policy=ApprovalPolicy(reviewers=["reviewer"]),
        actions=actions,
    )


def test_ci_escalation_graph_adds_stage_and_edges() -> None:
    definition = _ci_definition()
    graph = ci_escalation_graph(build_graph(definition), definition)
    stages = {stage.name: stage for stage in graph.stages}
    assert CI_ESCALATED_STAGE == "CI_ESCALATED"
    assert CI_ESCALATED_STAGE in stages
    assert stages[CI_ESCALATED_STAGE].kind is StageKind.ESCALATED
    assert stages[CI_ESCALATED_STAGE].step_id == "ci"
    edges = {(edge.source, edge.trigger, edge.target) for edge in graph.edges}
    assert ("CI", Trigger.ESCALATE, CI_ESCALATED_STAGE) in edges
    assert (CI_ESCALATED_STAGE, Trigger.RESUME, "CI") in edges
    assert (CI_ESCALATED_STAGE, Trigger.CANCEL, "CANCELLED") in edges
    assert (CI_ESCALATED_STAGE, Trigger.FAIL, "FAILED") in edges
    allowed = set(allowed_triggers(graph, CI_ESCALATED_STAGE))
    assert allowed == {"RESUME", "RETRIGGER", "CANCEL", "FAIL"}
    assert not ({"APPROVED", "COMPLETE", "ADVANCE"} & allowed)


def test_ci_escalation_graph_raises_on_stage_collision() -> None:
    definition = WorkflowDefinition(
        id="collide",
        name="Collide",
        version="1",
        steps=[
            WorkflowStepDef(
                id="ci",
                name="CI",
                type="INTEGRATION",
                stage="CI",
                action="run-pipeline",
                requires_approval=False,
            ),
            WorkflowStepDef(
                id="dup",
                name="Dup",
                type="SYSTEM",
                stage=CI_ESCALATED_STAGE,
                action="noop",
                requires_approval=False,
            ),
        ],
    )
    with pytest.raises(ValueError, match="collide"):
        ci_escalation_graph(build_graph(definition), definition)


def test_ci_escalation_graph_noop_when_no_ci_step() -> None:
    definition = WorkflowDefinition(
        id="no-ci",
        name="No CI",
        version="1",
        steps=[
            WorkflowStepDef(
                id="implement",
                name="Implement",
                type="AGENT",
                stage="IMPLEMENT",
                agent_type="implement",
                requires_approval=False,
                produces=["CODE"],
            )
        ],
    )
    graph = ci_escalation_graph(build_graph(definition), definition)
    assert all(stage.name != CI_ESCALATED_STAGE for stage in graph.stages)


def test_engine_escalates_pipeline_unknown_and_resumes_to_ci() -> None:
    calls = 0

    def _run_pipeline(request: Any) -> AgentResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            return AgentResult(
                request_id=request.request_id,
                agent_id=request.agent_id,
                status="FAILED",
                metrics=_METRICS,
                errors=[
                    PlatformError(
                        code="PIPELINE_UNKNOWN",
                        message="Pipeline cancelled",
                        category="INTEGRATION",
                        retryable=False,
                        timestamp=NOW,
                    )
                ],
            )
        return AgentResult(
            request_id=request.request_id,
            agent_id=request.agent_id,
            status="SUCCESS",
            metrics=_METRICS,
        )

    engine = _make_ci_engine(_run_pipeline)
    run = engine.start(task_id="task-1", project_id="proj-1")
    for _ in range(6):
        run = engine.tick(run.id)
        if run.state.stage == CI_ESCALATED_STAGE:
            break

    assert run.state.stage == CI_ESCALATED_STAGE
    escalated = [
        obs.event
        for obs in run.observations
        if obs.event is not None and obs.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert len(escalated) == 1
    assert escalated[0].metadata.get("reason") == "PIPELINE_UNKNOWN"
    assert (
        escalated[0].message
        == "Waiting for operator: CI pipeline result is unknown (cancelled or skipped)"
    )

    resumed = engine.resume(run.id, reason="Re-run CI", operator="op-1")
    assert resumed.state.stage == "CI"
    assert resumed.retry_attempts == 0

    for _ in range(4):
        resumed = engine.tick(run.id)
        if resumed.state.stage == "COMPLETED":
            break
    assert resumed.state.stage == "COMPLETED"


def test_engine_cancels_from_ci_escalated() -> None:
    def _unknown(request: Any) -> AgentResult:
        return AgentResult(
            request_id=request.request_id,
            agent_id=request.agent_id,
            status="FAILED",
            metrics=_METRICS,
            errors=[
                PlatformError(
                    code="PIPELINE_UNKNOWN",
                    message="Pipeline skipped",
                    category="INTEGRATION",
                    retryable=False,
                    timestamp=NOW,
                )
            ],
        )

    engine = _make_ci_engine(_unknown)
    run = engine.start(task_id="task-2", project_id="proj-1")
    for _ in range(6):
        run = engine.tick(run.id)
        if run.state.stage == CI_ESCALATED_STAGE:
            break

    assert run.state.stage == CI_ESCALATED_STAGE
    cancelled = engine.cancel(run.id)
    assert cancelled.state.stage == "CANCELLED"


def test_pipeline_unknown_escalates_regardless_of_retryable_and_sets_waiting_status() -> None:
    definition = WorkflowDefinition(
        id="ci-retry",
        name="CI Retry",
        version="1",
        steps=[
            WorkflowStepDef(
                id="ci",
                name="CI",
                type="INTEGRATION",
                stage="CI",
                action="run-pipeline",
                requires_approval=False,
                retry_policy=RetryPolicySettings(
                    max_attempts=3,
                    backoff_seconds=1,
                    retry_on=None,
                ),
            )
        ],
    )

    def _unknown_retryable(request: Any) -> AgentResult:
        return AgentResult(
            request_id=request.request_id,
            agent_id=request.agent_id,
            status="FAILED",
            metrics=_METRICS,
            errors=[
                PlatformError(
                    code="PIPELINE_UNKNOWN",
                    message="Pipeline cancelled",
                    category="INTEGRATION",
                    retryable=True,
                    timestamp=NOW,
                )
            ],
        )

    engine = _make_ci_engine(_unknown_retryable, definition=definition)
    run = engine.start(task_id="task-3", project_id="proj-1")
    run = engine.tick(run.id)
    assert run.state.stage == CI_ESCALATED_STAGE
    assert run.retry_attempts == 0
    assert run_status(engine._graph, run.state.stage) == "WAITING"


def test_pipeline_unknown_on_non_ci_step_does_not_escalate() -> None:
    definition = WorkflowDefinition(
        id="other-step",
        name="Other Step",
        version="1",
        steps=[
            WorkflowStepDef(
                id="merge",
                name="Await merge",
                type="SYSTEM",
                stage="READY_TO_MERGE",
                action="await-merge",
                requires_approval=False,
            )
        ],
    )

    def _unknown_other(request: Any) -> AgentResult:
        return AgentResult(
            request_id=request.request_id,
            agent_id=request.agent_id,
            status="FAILED",
            metrics=_METRICS,
            errors=[
                PlatformError(
                    code="PIPELINE_UNKNOWN",
                    message="Should not escalate",
                    category="INTEGRATION",
                    retryable=False,
                    timestamp=NOW,
                )
            ],
        )

    engine = _make_ci_engine(
        lambda r: AgentResult(
            request_id=r.request_id, agent_id=r.agent_id, status="SUCCESS", metrics=_METRICS
        ),
        definition=definition,
        extra_actions={"await-merge": _unknown_other},
    )
    run = engine.start(task_id="task-4", project_id="proj-1")
    run = engine.tick(run.id)
    assert run.state.stage == "FAILED"


def test_resume_from_ci_escalated_preserves_fix_budget() -> None:
    engine = _make_ci_engine(
        lambda r: AgentResult(
            request_id=r.request_id, agent_id=r.agent_id, status="SUCCESS", metrics=_METRICS
        )
    )
    run = engine.start(task_id="task-5", project_id="proj-1")
    with engine._edit(run.id) as stored:
        stored.state = RunState(stage=CI_ESCALATED_STAGE, revisions={FIX_STEP: 2})
    resumed = engine.resume(run.id, reason="Re-run CI", operator="op-1")
    assert resumed.state.stage == "CI"
    assert resumed.state.revisions[FIX_STEP] == 2


def test_fail_from_ci_escalated_transitions_to_failed() -> None:
    definition = _ci_definition()
    graph = ci_escalation_graph(build_graph(definition), definition)
    next_state = apply(graph, RunState(stage=CI_ESCALATED_STAGE, revisions={}), Trigger.FAIL)
    assert next_state.stage == "FAILED"


@pytest.mark.parametrize(
    ("code", "retryable", "ticks"),
    [
        ("PIPELINE_FAILED", False, 1),
        ("HOSTING_CONFIG", False, 1),
        ("HOSTING_ERROR", False, 1),
        ("PIPELINE_RUNNING", True, 2),
    ],
)
def test_other_ci_errors_keep_normal_failure_behavior(
    code: str,
    retryable: bool,
    ticks: int,
) -> None:
    now = NOW

    def _clock():
        return now

    definition = WorkflowDefinition(
        id="ci-err",
        name="CI Err",
        version="1",
        steps=[
            WorkflowStepDef(
                id="ci",
                name="CI",
                type="INTEGRATION",
                stage="CI",
                action="run-pipeline",
                requires_approval=False,
                retry_policy=RetryPolicySettings(
                    max_attempts=2,
                    backoff_seconds=1,
                    retry_on=["PIPELINE_RUNNING"],
                ),
            )
        ],
    )

    def _fail_ci(request: Any) -> AgentResult:
        return AgentResult(
            request_id=request.request_id,
            agent_id=request.agent_id,
            status="FAILED",
            metrics=_METRICS,
            errors=[
                PlatformError(
                    code=code,
                    message=f"{code} error",
                    category="INTEGRATION",
                    retryable=retryable,
                    timestamp=NOW,
                )
            ],
        )

    engine = _make_ci_engine(_fail_ci, definition=definition, clock=_clock)
    run = engine.start(task_id="task-6", project_id="proj-1")
    for _ in range(ticks):
        now = now + timedelta(seconds=5)
        run = engine.tick(run.id)
    assert run.state.stage == "FAILED"
    assert any(err.code == code for err in run.errors)
