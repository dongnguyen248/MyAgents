from __future__ import annotations

import json
from datetime import UTC, datetime

from asf.agents._shared.codegen import FixContext
from asf.agents.fix.prompts import FixPrompts, build_fix_messages
from asf.contracts.models import AgentRequest
from asf.orchestrator.code_loop import FIX_STEP
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_attempt_history import prepare_fix_step_inputs
from asf.state_machine.machine import RunState


def _req() -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        task_id="t1",
        project_id="p1",
        workflow_id="wf-1",
        agent_id="agent-fix",
        input={"ref": "HEAD"},
        context={},
        artifacts=[],
    )


def _ctx(attempt: int, *, guidance: str = "", rollback: str = "") -> FixContext:
    return FixContext(
        task_id="T1",
        spec_summary="spec",
        plan_summary="plan",
        task_summary="task",
        expected_files=("a.py",),
        existing_files={"a.py": "x = 1\n"},
        review_findings=(),
        previous_changeset=None,
        fix_attempt=attempt,
        operator_guidance=guidance,
        rollback_note=rollback,
    )


def test_escalating_fix_strategy_and_self_check_by_attempt() -> None:
    prompts = FixPrompts(system="sys")
    req = _req()

    p1 = json.loads(build_fix_messages(prompts, req, _ctx(1))[1].content)
    assert "Attempt 1" in p1["fixStrategy"]
    assert "mentally verify each failing test" in p1["fixStrategy"]

    p2 = json.loads(build_fix_messages(prompts, req, _ctx(2))[1].content)
    assert "Attempt 2" in p2["fixStrategy"]
    assert "diagnose the root cause" in p2["fixStrategy"]

    p3 = json.loads(
        build_fix_messages(
            prompts, req, _ctx(3, guidance="Check null guard", rollback="Rolled back v2")
        )[1].content
    )
    assert "Attempt 3" in p3["fixStrategy"]
    assert "2 distinct alternative hypotheses" in p3["fixStrategy"]
    assert p3["operatorGuidance"] == "Check null guard"
    assert list(p3.keys())[0] == "operatorGuidance"
    assert p3["rollbackWarning"] == "Rolled back v2"


def test_prepare_fix_step_inputs_passes_attempt_rollback_and_guidance() -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    run = WorkflowExecution(
        id="run-1",
        task_id="t1",
        project_id="p1",
        state=RunState(stage="CODE_FIX", revisions={FIX_STEP: 3}),
        started_at=now,
        updated_at=now,
        context={
            "_lastRollbackNote": "Attempt 2 caused REGRESSION",
            "_operatorGuidance": "Focus on parser.py",
        },
    )
    inputs: dict[str, object] = {}
    prepare_fix_step_inputs(run, "agent-fix", inputs)
    assert inputs["fixAttempt"] == 3
    assert inputs["rollbackNote"] == "Attempt 2 caused REGRESSION"
    assert inputs["operatorGuidance"] == "Focus on parser.py"
