from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.service import escalation_ops
from asf.api.service.escalation_ops import EscalationResume
from asf.api.service.now_activity import enrich_activity
from asf.api.service.review_state import escalation_waiting
from asf.contracts.models import ActivityEvent
from asf.orchestrator.execution import Observation, WorkflowExecution
from asf.state_machine.machine import RunState
from asf.workflow.definition import WorkflowStepDef

NOW = datetime(2026, 11, 30, tzinfo=UTC)
CI_ESCALATED_MSG = "Waiting for operator: CI pipeline result is unknown (cancelled or skipped)"


def _ci_step() -> WorkflowStepDef:
    return WorkflowStepDef(
        id="ci",
        name="CI",
        type="INTEGRATION",
        stage="CI",
        action="run-pipeline",
        requires_approval=False,
        consumes=["CODE"],
        produces=[],
    )


def _ci_escalated_run() -> WorkflowExecution:
    return WorkflowExecution(
        id="run-1",
        task_id="task-1",
        project_id="proj-1",
        state=RunState(stage="CI_ESCALATED", revisions={}),
        context={},
        definition={"id": "wf"},
        started_at=NOW,
        updated_at=NOW,
        observations=[
            Observation(
                id="obs-1",
                event=ActivityEvent(
                    id="obs-1",
                    timestamp=NOW,
                    project_id="proj-1",
                    task_id="task-1",
                    workflow_id="wf",
                    event_type="WORKFLOW_ESCALATED",
                    message=CI_ESCALATED_MSG,
                    metadata={"reason": "PIPELINE_UNKNOWN", "stage": "CI"},
                ),
            )
        ],
    )


class _FakeService:
    def __init__(self, run: WorkflowExecution, step: WorkflowStepDef) -> None:
        self._run = run
        self._step = step
        self.resumed_calls: list[tuple[str, str | None, str | None]] = []
        self.approval_decisions: list[tuple[str, str]] = []
        self.driven: list[str] = []

        class _Engine:
            def __init__(self, outer: _FakeService) -> None:
                self._outer = outer

            def resume(
                self,
                run_id: str,
                *,
                reason: str | None = None,
                operator: str | None = None,
            ) -> dict[str, Any]:
                self._outer.resumed_calls.append((run_id, reason, operator))
                return {"id": run_id, "stage": "CI"}

        self._engine = _Engine(self)

    def _operator_target(self, run_id: str) -> WorkflowExecution:
        return self._run

    def _stage_kind(self, run: WorkflowExecution, stage: str) -> str:
        return "ESCALATED"

    def _step_for_stage(self, run: WorkflowExecution, stage: str) -> WorkflowStepDef:
        return self._step

    def _agent_id_for_type(self, agent_type: str | None) -> str | None:
        return None

    def _operator_call(self, label: str, fn: Any) -> Any:
        return fn()

    def _record_approval_decision(
        self, run: WorkflowExecution, agent_id: str, decision: str
    ) -> None:
        self.approval_decisions.append((agent_id, decision))

    def _drive_in_background(self, run_id: str) -> None:
        self.driven.append(run_id)


def test_approve_escalated_run_rejects_ci_escalated() -> None:
    service = _FakeService(_ci_escalated_run(), _ci_step())
    with pytest.raises(ValueError, match="not an approval gate"):
        escalation_ops.approve_escalated_run(service, "run-1", reason="force", operator="op")


def test_resume_escalated_run_skips_guidance_when_agent_id_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _FakeService(_ci_escalated_run(), _ci_step())
    guidance_calls: list[str] = []

    def _fake_deliver(*args: Any, **kwargs: Any) -> None:
        guidance_calls.append("called")

    monkeypatch.setattr(escalation_ops, "deliver_guidance", _fake_deliver)
    req = EscalationResume(
        run_id="run-1",
        reason="Re-run CI",
        operator="op",
        guidance="Please check CI",
    )
    view = escalation_ops.resume_escalated_run(service, req)
    assert view["stage"] == "CI"
    assert service.resumed_calls == [("run-1", "Re-run CI", "op")]
    assert guidance_calls == []
    assert service.approval_decisions == []
    assert service.driven == ["run-1"]


def test_ci_escalated_waiting_and_now_activity_surface() -> None:
    run = _ci_escalated_run()
    step = _ci_step()
    waiting = escalation_waiting(
        run,
        step,
        {
            "kind": "NONE",
            "since": NOW.isoformat(),
            "reason": None,
            "retryAt": None,
            "budget": None,
            "suggestedActions": [],
        },
        {"used": 1, "max": 3},
    )
    assert waiting["kind"] == "ESCALATED"
    assert waiting["suggestedActions"] == ["retrigger_ci", "recheck_ci", "cancel"]
    assert waiting["budget"] is None
    assert waiting["reason"] == CI_ESCALATED_MSG
    assert waiting["escalationReason"] == "PIPELINE_UNKNOWN"

    fake_svc = SimpleNamespace(
        _step_for_stage=lambda r, s: step,
        _agent_id_for_type=lambda t: None,
        _workflow_status=lambda r: "ESCALATED",
        _waiting=lambda r, s: waiting,
    )
    enriched = enrich_activity(fake_svc, run, {**waiting, "stage": run.state.stage})
    assert enriched["phase"] == "ESCALATED"
    assert enriched["attempt"] is None
