from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from asf.common.constants.limits import MAX_TEST_STEP_TIMEOUT_SECONDS
from asf.orchestrator.engine import _effective_step_timeout
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine.machine import RunState
from asf.workflow.definition import WorkflowStepDef
from asf.workflow.loader import load_workflow


def test_software_development_test_step_timeout_covers_max_step_timeout() -> None:
    defn = load_workflow(Path("workflow-definitions/software-development.yaml"))
    test_step = next(s for s in defn.steps if s.id == "test")
    assert test_step.timeout is not None
    assert test_step.timeout >= MAX_TEST_STEP_TIMEOUT_SECONDS


def test_effective_step_timeout_uses_project_test_step_timeout() -> None:
    step = WorkflowStepDef(
        id="test",
        name="Test",
        type="AGENT",
        stage="TESTING",
        agent_type="test",
        requires_approval=False,
        timeout=60,
    )
    run = WorkflowExecution(
        id="run-1",
        task_id="T1",
        project_id="p1",
        state=RunState(stage="TESTING"),
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        context={"project": {"testStepTimeoutSeconds": 1800}},
    )
    assert _effective_step_timeout(step, run) == 1800


def test_test_stop_waiting_disables_skip_for_test_timeout_and_preserves_objects() -> None:
    pytest.importorskip("fastapi")
    from asf.api.service.review_state import _test_stop_waiting

    run = WorkflowExecution(
        id="run-2",
        task_id="T1",
        project_id="p1",
        state=RunState(stage="TEST_ESCALATED"),
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        context={
            "project": {
                "testCommands": [
                    {"argv": ["pytest", "-q"], "timeoutSeconds": 900, "stage": "gate"}
                ]
            }
        },
    )
    waiting: dict[str, Any] = {"escalationReason": "TEST_TIMEOUT"}
    _test_stop_waiting(run, waiting)
    assert "skip_tests" not in waiting["suggestedActions"]
    assert waiting["suggestedActions"] == ["resume", "replace_test_commands", "cancel"]
    assert waiting["testCommands"] == [
        {"argv": ["pytest", "-q"], "timeoutSeconds": 900, "stage": "gate"}
    ]
