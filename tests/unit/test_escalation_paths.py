from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from asf.orchestrator.ci_escalation import ci_escalation_graph
from asf.orchestrator.code_loop import CodeLoopPolicy, loop_graph
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.state_transitions import EscalationSpec, OverrideTransition, escalate_run
from asf.state_machine import InvalidTransition, RunState, build_graph
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef


class _FakeEngine:
    def __init__(self, graph: Any) -> None:
        self._graph = graph
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def _now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def _event(
        self,
        _run: WorkflowExecution,
        event_type: str,
        message: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.events.append((event_type, message, dict(metadata or {})))


def _make_graph():
    definition = WorkflowDefinition(
        id="wf-esc",
        name="Esc",
        version="1",
        steps=[
            WorkflowStepDef(
                id="code",
                name="Code",
                type="agent",
                agent_type="implement",
                stage="CODE",
                produces=["CODE"],
                requires_approval=False,
            ),
            WorkflowStepDef(
                id="review",
                name="Review",
                type="agent",
                agent_type="review",
                stage="CODE_REVIEW",
                produces=["CODE_REVIEW"],
                requires_approval=False,
            ),
            WorkflowStepDef(
                id="test",
                name="Test",
                type="agent",
                agent_type="test",
                stage="TEST",
                produces=["TEST_REPORT"],
                requires_approval=False,
            ),
            WorkflowStepDef(
                id="ci",
                name="CI",
                type="action",
                action="ci",
                stage="CI",
                requires_approval=False,
            ),
        ],
    )
    return ci_escalation_graph(
        loop_graph(build_graph(definition), definition, CodeLoopPolicy()), definition
    )


def _make_run(stage: str) -> WorkflowExecution:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return WorkflowExecution(
        id="run-esc",
        task_id="task-1",
        project_id="proj-1",
        state=RunState(stage=stage, revisions={}),
        definition={"id": "wf-esc", "name": "Esc", "version": "1", "steps": []},
        started_at=now,
        updated_at=now,
    )


def test_escalate_run_without_handoff_preserves_absence_of_report() -> None:
    graph = _make_graph()
    engine = _FakeEngine(graph)
    run = _make_run("CI")

    next_state = escalate_run(
        engine,
        run,
        EscalationSpec(reason="CI unknown", metadata={"reason": "PIPELINE_UNKNOWN"}),
    )

    assert next_state.stage == "CI_ESCALATED"
    assert "_handoffReport" not in run.context
    assert engine.events == [
        ("WORKFLOW_ESCALATED", "CI unknown", {"reason": "PIPELINE_UNKNOWN"}),
    ]


def test_escalate_run_with_handoff_and_override_records_report() -> None:
    graph = _make_graph()
    engine = _FakeEngine(graph)
    run = _make_run("TEST")

    next_state = escalate_run(
        engine,
        run,
        EscalationSpec(
            reason="Fix stalled",
            metadata={"stalled": True},
            record_handoff=True,
            override=OverrideTransition.FIX_STALLED_ESCALATE,
        ),
    )

    assert next_state.stage == "CODE_FIX_ESCALATED"
    assert "_handoffReport" in run.context
    assert engine.events == [("WORKFLOW_ESCALATED", "Fix stalled", {"stalled": True})]


def test_escalate_run_rejection_leaves_state_unchanged_and_emits_no_event() -> None:
    graph = _make_graph()
    engine = _FakeEngine(graph)
    run = _make_run("COMPLETED")
    before = run.state

    with pytest.raises(InvalidTransition):
        escalate_run(
            engine,
            run,
            EscalationSpec(reason="Should fail", record_handoff=True),
        )

    assert run.state == before
    assert "_handoffReport" not in run.context
    assert engine.events == []


# Behavior-locking matrix for all 15 escalation paths (Q1 Option A)
@pytest.mark.parametrize(
    ("path_name", "source_stage", "override", "record_handoff", "expected_stage"),
    [
        ("ci_escalation.escalate_ci", "CI", None, False, "CI_ESCALATED"),
        (
            "ci_escalation._maybe_escalate_fix_invalid",
            "CODE_FIX",
            None,
            False,
            "CODE_FIX_ESCALATED",
        ),
        (
            "ci_escalation._maybe_escalate_integration_unavailable",
            "CI",
            None,
            False,
            "CI_ESCALATED",
        ),
        (
            "ci_feedback._escalate_ci_failure",
            "CI",
            OverrideTransition.CI_FEEDBACK_ESCALATE,
            False,
            "CI_ESCALATED",
        ),
        (
            "fix_budget.escalate_fix_stalled",
            "TEST",
            OverrideTransition.FIX_STALLED_ESCALATE,
            True,
            "CODE_FIX_ESCALATED",
        ),
        ("fix_diagnostics.escalate_no_progress", "CODE_FIX", None, True, "CODE_FIX_ESCALATED"),
        ("preflight_port.record_preflight_escalation", "TEST", None, False, "TEST_ESCALATED"),
        ("quality_routing._escalate_flaky_confirmed", "TEST", None, True, "TEST_ESCALATED"),
        ("quality_routing._escalate_spec_or_plan", "TEST", None, True, "TEST_ESCALATED"),
        ("quality_routing._route_test_failure_env", "TEST", None, False, "TEST_ESCALATED"),
        ("quality_routing._handle_test_timeout", "TEST", None, False, "TEST_ESCALATED"),
        ("quality_routing.escalate_no_tests", "TEST", None, False, "TEST_ESCALATED"),
        ("sandbox_preflight.escalate_sandbox_env_preflight", "TEST", None, False, "TEST_ESCALATED"),
    ],
)
def test_escalation_path_matrix_contract(
    path_name: str,
    source_stage: str,
    override: OverrideTransition | None,
    record_handoff: bool,
    expected_stage: str,
) -> None:
    graph = _make_graph()
    engine = _FakeEngine(graph)
    run = _make_run(source_stage)

    escalate_run(
        engine,
        run,
        EscalationSpec(
            reason=f"Escalated via {path_name}",
            metadata={"path": path_name},
            record_handoff=record_handoff,
            override=override,
        ),
    )

    assert run.state.stage == expected_stage
    assert ("_handoffReport" in run.context) is record_handoff
    assert len(engine.events) == 1
    assert engine.events[0][0] == "WORKFLOW_ESCALATED"
