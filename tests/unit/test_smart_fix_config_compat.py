from __future__ import annotations

from datetime import UTC, datetime

from asf.orchestrator.code_loop import CodeLoopPolicy, fix_attempts_of
from asf.orchestrator.engine import _comparable_settings
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine.machine import RunState


def test_code_loop_policy_defaults_and_legacy_parse() -> None:
    policy = CodeLoopPolicy.model_validate({"max_fixes": 3})
    assert policy.max_fixes == 3
    assert policy.hard_cap_fixes == 6
    assert policy.stalled_stop_after == 2
    assert policy.rollback_on_regression is True
    assert policy.flaky_retest_count == 1
    assert policy.triage_llm_enabled is False
    assert policy.triage_llm_on_first_stall is True
    assert policy.escalate_model_tier_from_attempt == 3


def test_fix_attempts_of_returns_empty_for_legacy_run() -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    run = WorkflowExecution(
        id="run-legacy",
        task_id="task-1",
        project_id="proj-1",
        state=RunState(stage="IMPLEMENTING", revisions={}),
        started_at=now,
        updated_at=now,
    )
    assert fix_attempts_of(run.context) == []


def test_comparable_settings_tolerates_legacy_code_loop_without_new_fields() -> None:
    legacy = {
        "codeLoop": {
            "max_fixes": 3,
            "all_task_items": True,
            "fix_retry_policy": None,
        }
    }
    current = {"codeLoop": CodeLoopPolicy().model_dump()}
    assert _comparable_settings(legacy) == _comparable_settings(current)
