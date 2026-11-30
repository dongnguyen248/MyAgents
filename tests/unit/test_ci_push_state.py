"""Tests for typed pushed-commit SHA tracking on WorkflowExecution (Commit B)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

from asf.agents.base import AgentRuntime
from asf.approval.models import ApprovalPolicy
from asf.approval.service import ApprovalService
from asf.configuration.platform import RetryPolicySettings
from asf.contracts.models import (
    AgentMetadata,
    AgentRequest,
    AgentResult,
    Artifact,
    PlatformError,
    RunMetrics,
)
from asf.models.fake import ScriptedModelGateway
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import RunState
from asf.storage.memory import InMemoryApprovalRepository, InMemoryStore
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.unit.test_agent_base import DummyAgent

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
SHA1 = "a" * 40
SHA2 = "b" * 40
_METRICS = RunMetrics(duration_seconds=0.1, revision_count=0, attempt=1)


class _Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def _definition() -> WorkflowDefinition:
    return WorkflowDefinition(
        id="ci-push-wf",
        name="CI Push WF",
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
                retry_policy=RetryPolicySettings(
                    max_attempts=5,
                    backoff_seconds=30,
                    retry_on=["PIPELINE_RUNNING"],
                ),
            ),
        ],
    )


def _make_engine(
    handler: Any,
    *,
    clock: _Clock | None = None,
    store: InMemoryStore | None = None,
) -> Orchestrator:
    clk = clock or _Clock(T0)
    ids = count(1)
    runtime = AgentRuntime(
        models=ScriptedModelGateway([]),
        clock=clk,
        new_id=lambda: f"id-{next(ids)}",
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
            run_behavior=lambda req: (
                {"summary": "ok"},
                [
                    Artifact(
                        id=f"art-{next(ids)}",
                        type="CODE",
                        name="code",
                        version="1",
                        content={"text": "x"},
                        created_by="agent-implement",
                        created_at=clk(),
                    )
                ],
            ),
        )
    )
    approvals = (
        None
        if store is not None
        else ApprovalService(InMemoryApprovalRepository(), id_factory=runtime.new_id)
    )
    return Orchestrator(
        _definition(),
        registry,
        clock=clk,
        new_id=runtime.new_id,
        store=store,
        approvals=approvals,
        approval_policy=ApprovalPolicy(reviewers=["rev"]),
        actions={"run-pipeline": handler},
    )


def test_records_sha_on_failed_pipeline_running_and_passes_metadata_on_retry() -> None:
    clk = _Clock(T0)
    seen_requests: list[AgentRequest] = []
    store = InMemoryStore()

    def _ci(req: AgentRequest) -> AgentResult:
        seen_requests.append(req)
        if len(seen_requests) == 1:
            return AgentResult(
                request_id=req.request_id,
                agent_id=req.agent_id,
                status="FAILED",
                output={"commit": SHA1},
                metrics=_METRICS,
                errors=[
                    PlatformError(
                        code="PIPELINE_RUNNING",
                        message="running",
                        category="INTEGRATION",
                        retryable=True,
                        timestamp=clk(),
                    )
                ],
            )
        return AgentResult(
            request_id=req.request_id,
            agent_id=req.agent_id,
            status="SUCCESS",
            output={"commit": SHA1},
            metrics=_METRICS,
        )

    engine = _make_engine(_ci, clock=clk, store=store)
    run = engine.start(
        task_id="t1",
        project_id="p1",
        context={"lastPushedCommitSha": SHA2, "pushedAt": T0.isoformat()},
    )
    assert run.last_pushed_commit_sha is None
    assert run.pushed_at is None

    run = engine.tick(run.id)  # implement
    assert run.state.stage == "CI"

    run = engine.tick(run.id)  # ci attempt 1 -> PIPELINE_RUNNING
    assert "lastPushedCommitSha" not in seen_requests[0].metadata
    assert "pushedAt" not in seen_requests[0].metadata
    assert run.last_pushed_commit_sha == SHA1
    assert run.pushed_at == T0

    persisted = store.get_execution(run.id)
    assert persisted.last_pushed_commit_sha == SHA1
    assert persisted.pushed_at == T0

    clk.advance(60)
    run = engine.tick(run.id)  # ci attempt 2 -> SUCCESS with same SHA
    assert seen_requests[1].metadata["lastPushedCommitSha"] == SHA1
    assert seen_requests[1].metadata["pushedAt"] == T0.isoformat()
    assert run.pushed_at == T0  # unchanged for same SHA


def test_invalid_sha_is_ignored_without_failing_run() -> None:
    clk = _Clock(T0)

    def _ci(req: AgentRequest) -> AgentResult:
        return AgentResult(
            request_id=req.request_id,
            agent_id=req.agent_id,
            status="SUCCESS",
            output={"commit": "NOT-A-VALID-40-HEX-SHA"},
            metrics=_METRICS,
        )

    engine = _make_engine(_ci, clock=clk)
    run = engine.start(task_id="t2", project_id="p1")
    run = engine.tick(run.id)
    run = engine.tick(run.id)
    assert run.state.stage == "COMPLETED"
    assert run.last_pushed_commit_sha is None
    assert run.pushed_at is None


def test_legacy_payload_without_new_fields_validates_and_resume_fork_starts_none() -> None:
    legacy = WorkflowExecution(
        id="legacy-1",
        task_id="t3",
        project_id="p1",
        state=RunState(stage="CI", revisions={}),
        context={},
        definition={"id": "ci-push-wf"},
        started_at=T0,
        updated_at=T0,
    )
    raw = legacy.model_dump()
    raw.pop("last_pushed_commit_sha", None)
    raw.pop("pushed_at", None)
    import json

    parsed = WorkflowExecution.model_validate_json(json.dumps(raw, default=str))
    assert parsed.last_pushed_commit_sha is None
    assert parsed.pushed_at is None

    clk = _Clock(T0)

    def _fail_ci(req: AgentRequest) -> AgentResult:
        return AgentResult(
            request_id=req.request_id,
            agent_id=req.agent_id,
            status="FAILED",
            output={"commit": SHA1},
            metrics=_METRICS,
            errors=[
                PlatformError(
                    code="PIPELINE_FAILED",
                    message="boom",
                    category="INTEGRATION",
                    retryable=False,
                    timestamp=clk(),
                )
            ],
        )

    engine = _make_engine(_fail_ci, clock=clk)
    run = engine.start(task_id="t4", project_id="p1")
    run = engine.tick(run.id)
    run = engine.tick(run.id)
    assert run.state.stage == "FAILED"
    assert run.last_pushed_commit_sha == SHA1

    forked = engine.resume_failed(run.id)
    assert forked.id != run.id
    assert forked.last_pushed_commit_sha is None
    assert forked.pushed_at is None
