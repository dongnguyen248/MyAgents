from __future__ import annotations

from datetime import UTC, datetime
from itertools import count
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from fastapi.testclient import TestClient

from asf.api.app import create_app
from asf.api.service import FactoryService
from asf.approval.models import ApprovalPolicy
from asf.approval.service import ApprovalService
from asf.configuration.project import ProjectProfile
from asf.contracts.models import Artifact
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.code_loop import (
    ESCALATED_STAGE,
    FIX_STEP,
    TEST_ESCALATED_STAGE,
    CodeLoopPolicy,
)
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.test_ops import SkipRequest, skip_tests
from asf.state_machine.machine import RunState
from asf.storage.memory import InMemoryApprovalRepository
from asf.workflow.loader import load_workflow


def _make_service(tmp_path) -> FactoryService:
    ids = count(1)
    definition = load_workflow(Path("workflow-definitions/software-development.yaml"))
    engine = Orchestrator(
        definition,
        AgentRegistry(),
        clock=lambda: datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
        new_id=lambda: f"run-child-{next(ids)}",
        approvals=ApprovalService(
            InMemoryApprovalRepository(), id_factory=lambda: f"app-{next(ids)}"
        ),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
        code_loop=CodeLoopPolicy(max_fixes=3, hard_cap_fixes=6),
    )
    profile = ProjectProfile.model_validate(
        {
            "id": "p1",
            "name": "Project 1",
            "technology": {"language": "python"},
            "workflow": "feature-dev",
            "repository": {"path": str(tmp_path)},
        }
    )
    return FactoryService(engine, projects={"p1": profile})


def _seed_escalated_run(
    service: FactoryService,
    *,
    run_id: str = "run-esc-1",
    stage: str = ESCALATED_STAGE,
    reason: str = "CODE_BUG",
    revisions: dict[str, int] | None = None,
) -> WorkflowExecution:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    spec = Artifact(
        id="spec-1",
        type="SPEC",
        name="SPEC.md",
        version="v1",
        created_by="agent-spec",
        content={"markdown": "# SPEC"},
        created_at=now,
    )
    plan = Artifact(
        id="plan-1",
        type="PLAN",
        name="PLAN.md",
        version="v1",
        created_by="agent-plan",
        content={"markdown": "# PLAN"},
        created_at=now,
    )
    code = Artifact(
        id="code-1",
        type="CODE",
        name="CODE.json",
        version="v1",
        created_by="agent-fix",
        content={"changeSet": {"changes": []}},
        created_at=now,
    )
    run = WorkflowExecution(
        id=run_id,
        task_id="task-1",
        project_id="p1",
        state=RunState(stage=stage, revisions=revisions or {FIX_STEP: 3}),
        definition=service._engine._definition.to_contract(),
        settings=service._engine._settings(),
        artifacts={"SPEC": spec, "PLAN": plan, "CODE": code},
        context={"_fixAttempts": [{"attempt": 1, "outcome": "PROGRESS"}]},
        started_at=now,
        updated_at=now,
    )
    service._engine._runs[run_id] = run
    if run_id not in service._tracked:
        service._tracked.append(run_id)
    service._invalidate_runs_cache()
    service._engine._event(
        run,
        "WORKFLOW_ESCALATED",
        f"Escalated: {reason}",
        metadata={"reason": reason},
    )
    return run


def test_resume_escalation_preserves_attempts_and_adds_extra_fixes(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _make_service(tmp_path)
    monkeypatch.setattr(service, "_drive_in_background", lambda run_id: None)
    _seed_escalated_run(service, revisions={FIX_STEP: 3})
    client = TestClient(create_app(service))

    bad = client.post(
        "/runs/run-esc-1/escalation/resume",
        json={"reason": "Retry", "extraFixes": 25},
    )
    assert bad.status_code == 422

    resp = client.post(
        "/runs/run-esc-1/escalation/resume",
        json={"reason": "Grant extra attempts", "extraFixes": 3, "guidance": "Check edge case"},
    )
    assert resp.status_code == 200
    run = service._engine.get("run-esc-1")
    assert run.state.revisions[FIX_STEP] == 4
    assert run.context["_extraFixBudget"] == 3
    assert run.context["_operatorGuidance"] == "Check edge case"
    assert len(run.context["_fixAttempts"]) == 1
    actions = [
        obs.event.metadata
        for obs in run.observations
        if obs.event is not None and obs.event.event_type == "WORKFLOW_OPERATOR_ACTION"
    ]
    assert actions and actions[-1]["action"] == "resume"
    assert actions[-1]["params"]["extraFixes"] == 3


def test_rewind_escalation_creates_child_run_for_implement_and_plan(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _make_service(tmp_path)
    monkeypatch.setattr(service, "_drive_in_background", lambda run_id: None)
    _seed_escalated_run(service, run_id="run-esc-2")
    client = TestClient(create_app(service))

    bad_stage = client.post(
        "/runs/run-esc-2/escalation/rewind",
        json={"targetStage": "INVALID", "reason": "Bad"},
    )
    assert bad_stage.status_code == 422

    impl_resp = client.post(
        "/runs/run-esc-2/escalation/rewind",
        json={"targetStage": "IMPLEMENTING", "reason": "Re-implement cleanly"},
    )
    assert impl_resp.status_code == 200
    child_id = impl_resp.json()["id"]
    assert child_id != "run-esc-2"
    child = service._engine.get(child_id)
    assert child.state.stage == "IMPLEMENTING"
    assert "SPEC" in child.artifacts and "PLAN" in child.artifacts
    assert "CODE" not in child.artifacts
    assert child.context["parentRunId"] == "run-esc-2"
    assert child.context["rewindTargetStage"] == "IMPLEMENTING"

    plan_resp = client.post(
        "/runs/run-esc-2/escalation/rewind",
        json={"targetStage": "PLAN", "reason": "Rethink architecture"},
    )
    assert plan_resp.status_code == 200
    plan_child = service._engine.get(plan_resp.json()["id"])
    assert plan_child.state.stage == "PLAN_DRAFT"
    assert "SPEC" in plan_child.artifacts
    assert "PLAN" not in plan_child.artifacts


def test_skip_tests_allows_test_issue_and_rejects_code_bug(tmp_path) -> None:
    service = _make_service(tmp_path)
    flaky_run = _seed_escalated_run(
        service, run_id="run-flaky", stage=TEST_ESCALATED_STAGE, reason="TEST_ISSUE"
    )
    assert flaky_run.state.stage == TEST_ESCALATED_STAGE
    resumed = skip_tests(
        service._engine,
        SkipRequest(run_id="run-flaky", reason="Flaky external timer", operator="alice"),
    )
    actions = [
        obs.event.metadata
        for obs in resumed.observations
        if obs.event is not None and obs.event.event_type == "WORKFLOW_OPERATOR_ACTION"
    ]
    assert actions and actions[-1]["action"] == "skip"

    _seed_escalated_run(
        service, run_id="run-code-bug", stage=TEST_ESCALATED_STAGE, reason="CODE_BUG"
    )
    with pytest.raises(ValueError, match="TEST_ISSUE"):
        skip_tests(
            service._engine,
            SkipRequest(run_id="run-code-bug", reason="Try to skip code bug"),
        )


def test_cancel_emits_operator_audit_event(tmp_path) -> None:
    service = _make_service(tmp_path)
    _seed_escalated_run(service, run_id="run-cancel")
    cancelled = service._engine.cancel("run-cancel")
    actions = [
        obs.event.metadata
        for obs in cancelled.observations
        if obs.event is not None and obs.event.event_type == "WORKFLOW_OPERATOR_ACTION"
    ]
    assert actions and actions[-1]["action"] == "cancel"
