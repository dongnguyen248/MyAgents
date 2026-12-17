from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from asf.orchestrator.ci_escalation import ci_escalation_graph
from asf.orchestrator.code_loop import CodeLoopPolicy, loop_graph
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.state_transitions import (
    restore_state,
    set_revisions,
    transition,
    update_revisions,
)
from asf.state_machine import InvalidTransition, RunState, Trigger, build_graph
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef


def _make_definition(*, gated: bool = False) -> WorkflowDefinition:
    steps = [
        WorkflowStepDef(
            id="plan",
            name="Plan",
            type="agent",
            agent_type="plan",
            stage="PLAN",
            requires_approval=gated,
            max_revisions=2 if gated else None,
        ),
        WorkflowStepDef(
            id="code",
            name="Implement",
            type="agent",
            agent_type="implement",
            stage="CODE",
            requires_approval=False,
        ),
    ]
    return WorkflowDefinition(id="wf-1", name="Test", version="1", steps=steps)


def _make_run(stage: str = "NEW", revisions: dict[str, int] | None = None) -> WorkflowExecution:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return WorkflowExecution(
        id="run-1",
        task_id="task-1",
        project_id="proj-1",
        state=RunState(stage=stage, revisions=revisions or {}),
        definition={"id": "wf-1", "name": "Test", "version": "1", "steps": []},
        started_at=now,
        updated_at=now,
    )


def test_transition_covers_plain_and_terminal_edges() -> None:
    graph = build_graph(_make_definition(gated=False))

    run = _make_run("NEW")
    assert transition(graph, run, Trigger.START).stage == "PLAN"
    assert transition(graph, run, Trigger.COMPLETE).stage == "CODE"
    assert transition(graph, run, Trigger.COMPLETE).stage == "COMPLETED"

    for trigger, expected in (
        (Trigger.FAIL, "FAILED"),
        (Trigger.CANCEL, "CANCELLED"),
        (Trigger.BLOCK, "BLOCKED"),
        (Trigger.COMPLETE_WITH_WARNINGS, "COMPLETED_WITH_WARNINGS"),
    ):
        branch_run = _make_run("PLAN")
        assert transition(graph, branch_run, trigger).stage == expected


def test_transition_covers_gated_step_and_revision_guards() -> None:
    graph = build_graph(_make_definition(gated=True))
    run = _make_run("NEW")

    assert transition(graph, run, Trigger.START).stage == "PLAN_DRAFT"
    assert transition(graph, run, Trigger.COMPLETE).stage == "PLAN_REVIEW"
    assert transition(graph, run, Trigger.REQUEST_CHANGES).stage == "PLAN_REJECTED"
    assert transition(graph, run, Trigger.REVISE).stage == "PLAN_DRAFT"
    assert run.state.revisions["plan"] == 1

    assert transition(graph, run, Trigger.COMPLETE).stage == "PLAN_REVIEW"
    assert transition(graph, run, Trigger.REJECTED).stage == "PLAN_REJECTED"
    assert transition(graph, run, Trigger.REVISE).stage == "PLAN_DRAFT"
    assert run.state.revisions["plan"] == 2

    assert transition(graph, run, Trigger.COMPLETE).stage == "PLAN_REVIEW"
    assert transition(graph, run, Trigger.REJECTED).stage == "PLAN_REJECTED"
    assert transition(graph, run, Trigger.REVISE).stage == "PLAN_ESCALATED"
    assert transition(graph, run, Trigger.RESUME).stage == "PLAN_DRAFT"
    assert transition(graph, run, Trigger.ESCALATE).stage == "PLAN_ESCALATED"
    assert transition(graph, run, Trigger.APPROVED).stage == "PLAN_APPROVED"
    assert transition(graph, run, Trigger.ADVANCE).stage == "CODE"


def test_transition_covers_code_loop_and_ci_edges() -> None:
    definition = WorkflowDefinition(
        id="wf-cl",
        name="CodeLoop",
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
    graph = ci_escalation_graph(
        loop_graph(build_graph(definition), definition, CodeLoopPolicy()), definition
    )

    run = _make_run("CI")
    assert transition(graph, run, Trigger.ESCALATE).stage == "CI_ESCALATED"
    assert transition(graph, run, Trigger.RETRIGGER).stage == "TEST"
    run = _make_run("CI")
    assert transition(graph, run, Trigger.ESCALATE).stage == "CI_ESCALATED"
    assert transition(graph, run, Trigger.CI_FIX).stage == "CODE_FIX"
    assert transition(graph, run, Trigger.ESCALATE).stage == "CODE_FIX_ESCALATED"
    assert transition(graph, run, Trigger.RESUME).stage == "CODE_FIX"
    assert transition(graph, run, Trigger.COMPLETE).stage == "CODE_REVIEW"
    assert transition(graph, _make_run("CODE_FIX_ESCALATED"), Trigger.ADVANCE).stage == "TEST"


def test_transition_rejects_invalid_and_preserves_state_without_events() -> None:
    graph = build_graph(_make_definition(gated=False))
    run = _make_run("COMPLETED", {"plan": 1})
    before_state = run.state
    events: list[SimpleNamespace] = []

    with pytest.raises(InvalidTransition) as exc_info:
        transition(graph, run, Trigger.COMPLETE)

    assert run.state == before_state
    assert events == []
    assert "COMPLETED" in str(exc_info.value)
    assert "COMPLETE" in str(exc_info.value)


def test_revision_and_restore_helpers() -> None:
    run = _make_run("CODE_FIX", {"code_fix": 1})

    updated = update_revisions(run, {"code_fix": 2, "extra": 3})
    assert updated.stage == "CODE_FIX"
    assert dict(run.state.revisions) == {"code_fix": 2, "extra": 3}

    replaced = set_revisions(run, {"plan": 1})
    assert replaced.stage == "CODE_FIX"
    assert dict(run.state.revisions) == {"plan": 1}

    saved = RunState(stage="CODE", revisions={})
    restore_state(run, saved)
    assert run.state == saved
