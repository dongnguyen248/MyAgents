from __future__ import annotations

from datetime import UTC, datetime

import pytest

from asf.orchestrator.ci_escalation import ci_escalation_graph
from asf.orchestrator.code_loop import CodeLoopPolicy, loop_graph
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.state_transitions import OverrideTransition, apply_override
from asf.state_machine import InvalidTransition, RunState, build_graph
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef

_TERMINAL_STAGES = (
    "COMPLETED",
    "COMPLETED_WITH_WARNINGS",
    "FAILED",
    "CANCELLED",
    "BLOCKED",
)


def _make_full_graph():
    definition = WorkflowDefinition(
        id="wf-ovr",
        name="Overrides",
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


def _make_run(stage: str, revisions: dict[str, int] | None = None) -> WorkflowExecution:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return WorkflowExecution(
        id="run-ovr",
        task_id="task-1",
        project_id="proj-1",
        state=RunState(stage=stage, revisions=revisions or {}),
        definition={"id": "wf-ovr", "name": "Overrides", "version": "1", "steps": []},
        started_at=now,
        updated_at=now,
    )


@pytest.mark.parametrize("source_stage", ["CI", "CODE_FIX", "TEST", "CODE_REVIEW"])
def test_ci_feedback_escalate_override_allows_non_terminal(source_stage: str) -> None:
    graph = _make_full_graph()
    run = _make_run(source_stage, {"code_fix": 2})

    next_state = apply_override(graph, run, OverrideTransition.CI_FEEDBACK_ESCALATE)
    assert next_state.stage == "CI_ESCALATED"
    assert dict(run.state.revisions) == {"code_fix": 2}


def test_fix_budget_extend_override_moves_to_code_fix_with_revisions() -> None:
    graph = _make_full_graph()
    run = _make_run("CODE_FIX_ESCALATED", {"code_fix": 3})

    next_state = apply_override(
        graph,
        run,
        OverrideTransition.FIX_BUDGET_EXTEND,
        revisions={**run.state.revisions, "code_fix": 4},
    )
    assert next_state.stage == "CODE_FIX"
    assert dict(run.state.revisions) == {"code_fix": 4}


@pytest.mark.parametrize("source_stage", ["TEST", "CODE_FIX", "CODE_REVIEW"])
def test_fix_stalled_escalate_override_allows_non_terminal(source_stage: str) -> None:
    graph = _make_full_graph()
    run = _make_run(source_stage, {"code_fix": 1})

    next_state = apply_override(graph, run, OverrideTransition.FIX_STALLED_ESCALATE)
    assert next_state.stage == "CODE_FIX_ESCALATED"
    assert dict(run.state.revisions) == {"code_fix": 1}


def test_completed_downgrade_to_warnings_override() -> None:
    graph = _make_full_graph()
    run = _make_run("COMPLETED", {"code_fix": 1})

    next_state = apply_override(
        graph,
        run,
        OverrideTransition.COMPLETED_DOWNGRADE_TO_WARNINGS,
    )
    assert next_state.stage == "COMPLETED_WITH_WARNINGS"
    assert dict(run.state.revisions) == {"code_fix": 1}


@pytest.mark.parametrize("terminal_stage", _TERMINAL_STAGES)
@pytest.mark.parametrize(
    ("override", "expected_target"),
    [
        (OverrideTransition.CI_FEEDBACK_ESCALATE, "CI_ESCALATED"),
        (OverrideTransition.FIX_STALLED_ESCALATE, "CODE_FIX_ESCALATED"),
        (OverrideTransition.FIX_BUDGET_EXTEND, "CODE_FIX"),
    ],
)
def test_overrides_reject_terminal_stages_and_preserve_state(
    terminal_stage: str,
    override: OverrideTransition,
    expected_target: str,
) -> None:
    graph = _make_full_graph()
    run = _make_run(terminal_stage, {"code_fix": 2})
    before = run.state

    with pytest.raises(InvalidTransition) as exc_info:
        apply_override(graph, run, override)

    assert run.state == before
    msg = str(exc_info.value)
    assert override.value in msg
    assert terminal_stage in msg
    assert expected_target in msg


def test_completed_downgrade_rejects_non_completed_stage() -> None:
    graph = _make_full_graph()
    run = _make_run("FAILED")
    before = run.state

    with pytest.raises(InvalidTransition) as exc_info:
        apply_override(graph, run, OverrideTransition.COMPLETED_DOWNGRADE_TO_WARNINGS)

    assert run.state == before
    msg = str(exc_info.value)
    assert OverrideTransition.COMPLETED_DOWNGRADE_TO_WARNINGS.value in msg
    assert "FAILED" in msg
    assert "COMPLETED_WITH_WARNINGS" in msg


def test_override_rejects_when_target_stage_missing_from_graph() -> None:
    plain_def = WorkflowDefinition(
        id="wf-plain",
        name="Plain",
        version="1",
        steps=[
            WorkflowStepDef(
                id="code",
                name="Code",
                type="agent",
                agent_type="implement",
                stage="CODE",
                requires_approval=False,
            )
        ],
    )
    graph = build_graph(plain_def)
    run = _make_run("CODE")
    before = run.state

    with pytest.raises(InvalidTransition) as exc_info:
        apply_override(graph, run, OverrideTransition.CI_FEEDBACK_ESCALATE)

    assert run.state == before
    msg = str(exc_info.value)
    assert OverrideTransition.CI_FEEDBACK_ESCALATE.value in msg
    assert "CODE" in msg
    assert "CI_ESCALATED" in msg
