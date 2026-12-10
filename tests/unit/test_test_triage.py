from __future__ import annotations

from datetime import UTC, datetime

from asf.contracts.models import Artifact
from asf.orchestrator.code_loop import CodeLoopPolicy
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_outcome import OUTCOME_STALLED
from asf.orchestrator.test_triage import (
    TRIAGE_CODE_BUG,
    TRIAGE_SPEC_OR_PLAN_ISSUE,
    TRIAGE_TEST_ISSUE,
    triage_test_failure,
)
from asf.state_machine.machine import RunState


def _report(text: str) -> Artifact:
    return Artifact(
        id="rep-1",
        type="TEST_REPORT",
        name="TEST_REPORT.md",
        version="1",
        created_by="agent-test",
        created_at=datetime(2026, 12, 10, tzinfo=UTC),
        content={
            "report": {
                "summary": "failed",
                "commands": [{"argv": ["pytest"], "exitCode": 1, "stdout": text}],
            }
        },
    )


def _run(context: dict[str, object] | None = None) -> WorkflowExecution:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    return WorkflowExecution(
        id="run-1",
        task_id="t1",
        project_id="p1",
        state=RunState(stage="TESTING", revisions={}),
        started_at=now,
        updated_at=now,
        context=context or {},
    )


def test_triage_flaky_reruns_once_and_respects_cap() -> None:
    policy = CodeLoopPolicy(flaky_retest_count=1)
    run = _run()
    rep = _report("FAILED test_x - TimeoutError: operation timed out")

    d1 = triage_test_failure(run, rep, policy)
    assert d1.triage_class == TRIAGE_TEST_ISSUE
    assert d1.should_retest_flaky is True

    run.context["_flakyRerunsUsed"] = 1
    d2 = triage_test_failure(run, rep, policy)
    assert d2.triage_class == TRIAGE_CODE_BUG
    assert d2.should_retest_flaky is False


def test_triage_spec_conflict_and_llm_on_first_stall() -> None:
    policy = CodeLoopPolicy(triage_llm_enabled=False, triage_llm_on_first_stall=True)
    run = _run()
    d_spec = triage_test_failure(
        run, _report("AssertionError: contradicts spec requirement"), policy
    )
    assert d_spec.triage_class == TRIAGE_SPEC_OR_PLAN_ISSUE
    assert d_spec.should_escalate is True

    run2 = _run({"_fixAttempts": [{"outcome": OUTCOME_STALLED}]})
    d_llm = triage_test_failure(
        run2,
        _report("AssertionError: expected 1 == 2"),
        policy,
        llm_classifier=lambda _r, _rep: (TRIAGE_SPEC_OR_PLAN_ISSUE, "Spec unclear"),
    )
    assert d_llm.triage_class == TRIAGE_SPEC_OR_PLAN_ISSUE
    assert d_llm.should_escalate is True
