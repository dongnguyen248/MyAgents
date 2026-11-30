from __future__ import annotations

from collections.abc import Callable
from itertools import count
from typing import Any

from asf.agents.base import AgentRuntime
from asf.approval.models import ApprovalPolicy
from asf.approval.service import ApprovalService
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
from asf.state_machine import StageKind, Trigger
from asf.state_machine.graph import build_graph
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


def _make_ci_engine(handler: Callable[[Any], AgentResult]) -> Orchestrator:
    ids = count(1)
    runtime = AgentRuntime(
        models=ScriptedModelGateway([]),
        clock=lambda: NOW,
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
    return Orchestrator(
        _ci_definition(),
        registry,
        clock=runtime.clock,
        new_id=runtime.new_id,
        approvals=approvals,
        approval_policy=ApprovalPolicy(reviewers=["reviewer"]),
        actions={"run-pipeline": handler},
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
