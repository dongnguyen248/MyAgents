from __future__ import annotations

from datetime import UTC, datetime

from asf.contracts.models import Artifact
from asf.orchestrator.code_loop import FIX_STAGE, FIX_STEP, CodeLoopPolicy
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_budget import (
    evaluate_test_failure,
    should_extend_fix_budget,
)
from asf.orchestrator.fix_outcome import (
    OUTCOME_PROGRESS,
    FixAttemptEntry,
    record_fix_attempt,
)
from asf.state_machine.machine import RunState


class _DummyEngine:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, object]]] = []

    def _clock(self) -> datetime:
        return datetime(2026, 12, 10, tzinfo=UTC)

    def _event(
        self,
        run: WorkflowExecution,
        event_type: str,
        message: str,
        metadata: dict[str, object] | None = None,
    ) -> None:
        self.events.append((event_type, message, metadata or {}))


def _report(rep_id: str, failed_tests: list[str], passed: int) -> Artifact:
    lines = [f"FAILED {name} - AssertionError" for name in failed_tests]
    lines.append(f"{len(failed_tests)} failed, {passed} passed in 0.10s")
    return Artifact(
        id=rep_id,
        type="TEST_REPORT",
        name="TEST_REPORT.md",
        version="1",
        created_by="agent-test",
        created_at=datetime(2026, 12, 10, tzinfo=UTC),
        content={
            "report": {
                "summary": "failed",
                "commands": [{"argv": ["pytest"], "exitCode": 1, "stdout": "\n".join(lines)}],
            }
        },
    )


def _code(cid: str, ver: str, content: str) -> Artifact:
    return Artifact(
        id=cid,
        type="CODE",
        name="CODE.json",
        version=ver,
        created_by="agent-fix",
        created_at=datetime(2026, 12, 10, tzinfo=UTC),
        content={
            "changeSet": {"changes": [{"path": "a.py", "operation": "modify", "content": content}]}
        },
    )


def test_stalled_early_stop_and_alternating_not_stopped() -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    eng = _DummyEngine()
    run = WorkflowExecution(
        id="run-1",
        task_id="t1",
        project_id="p1",
        state=RunState(stage="TESTING", revisions={FIX_STEP: 0}),
        started_at=now,
        updated_at=now,
    )
    policy = CodeLoopPolicy(max_fixes=3, hard_cap_fixes=6, stalled_stop_after=2)

    r0 = _report("r0", ["tests/t.py::t1", "tests/t.py::t2"], 1)
    run.artifact_history[r0.id] = r0
    assert evaluate_test_failure(eng, run, r0, policy) is None  # type: ignore[arg-type]

    # Attempt 1: STALLED
    run.state = RunState(stage="TESTING", revisions={FIX_STEP: 1})
    r1 = _report("r1", ["tests/t.py::t1", "tests/t.py::t2"], 1)
    run.artifact_history[r1.id] = r1
    assert evaluate_test_failure(eng, run, r1, policy) is None  # type: ignore[arg-type]

    # Attempt 2: PROGRESS (alternating STALLED -> PROGRESS -> STALLED must NOT early-stop)
    run.state = RunState(stage="TESTING", revisions={FIX_STEP: 2})
    r2 = _report("r2", ["tests/t.py::t1"], 2)
    run.artifact_history[r2.id] = r2
    assert evaluate_test_failure(eng, run, r2, policy) is None  # type: ignore[arg-type]

    # Attempt 3: STALLED (only 1 consecutive stall)
    run.state = RunState(stage="TESTING", revisions={FIX_STEP: 3})
    r3 = _report("r3", ["tests/t.py::t1"], 2)
    run.artifact_history[r3.id] = r3
    assert evaluate_test_failure(eng, run, r3, policy) is None  # type: ignore[arg-type]

    # Attempt 4: STALLED again -> 2 consecutive stalls -> early stop!
    run.state = RunState(stage="TESTING", revisions={FIX_STEP: 4})
    r4 = _report("r4", ["tests/t.py::t1"], 2)
    run.artifact_history[r4.id] = r4
    msg = evaluate_test_failure(eng, run, r4, policy)  # type: ignore[arg-type]
    assert msg is not None and "stalled" in msg.lower()


def test_regression_rolls_back_to_best_code_snapshot() -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    eng = _DummyEngine()
    c1 = _code("c1", "1", "good")
    c2 = _code("c2", "2", "better")
    c3 = _code("c3", "3", "bad_regression")
    run = WorkflowExecution(
        id="run-2",
        task_id="t1",
        project_id="p1",
        state=RunState(stage="TESTING", revisions={FIX_STEP: 0}),
        started_at=now,
        updated_at=now,
    )
    for art in (c1, c2, c3):
        run.artifact_history[art.id] = art
    run.artifacts["CODE"] = c1
    policy = CodeLoopPolicy(max_fixes=3, rollback_on_regression=True)

    r0 = _report("r0", ["tests/t.py::t1", "tests/t.py::t2"], 1)
    run.artifact_history[r0.id] = r0
    evaluate_test_failure(eng, run, r0, policy)  # type: ignore[arg-type]

    # Attempt 1 -> PROGRESS (c2 has only 1 fail)
    run.state = RunState(stage="TESTING", revisions={FIX_STEP: 1})
    run.artifacts["CODE"] = c2
    r1 = _report("r1", ["tests/t.py::t1"], 2)
    run.artifact_history[r1.id] = r1
    evaluate_test_failure(eng, run, r1, policy)  # type: ignore[arg-type]

    # Attempt 2 -> REGRESSION (c3 introduces t3) -> rolls back to c2!
    run.state = RunState(stage="TESTING", revisions={FIX_STEP: 2})
    run.artifacts["CODE"] = c3
    r2 = _report("r2", ["tests/t.py::t1", "tests/t.py::t3"], 1)
    run.artifact_history[r2.id] = r2
    evaluate_test_failure(eng, run, r2, policy)  # type: ignore[arg-type]

    assert run.artifacts["CODE"].id == "c2"
    assert "rolled back to CODE v2" in run.context["_lastRollbackNote"]


def test_dynamic_extension_and_hard_cap() -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    run = WorkflowExecution(
        id="run-3",
        task_id="t1",
        project_id="p1",
        state=RunState(stage=FIX_STAGE, revisions={FIX_STEP: 3}),
        started_at=now,
        updated_at=now,
    )
    policy = CodeLoopPolicy(max_fixes=3, hard_cap_fixes=6)
    record_fix_attempt(
        run,
        FixAttemptEntry(
            attempt_number=3,
            timestamp=now.isoformat(),
            model="m",
            failing_tests_before=("t1", "t2"),
            analysis_summary="",
            modified_files=("a.py",),
            passed_after=2,
            failed_after=1,
            failing_tests_after=("t2",),
            fingerprint="fp",
            outcome=OUTCOME_PROGRESS,
        ),
    )
    can_ext, cap = should_extend_fix_budget(run, policy, 3)
    assert can_ext is True and cap == 6

    can_ext_at_cap, _ = should_extend_fix_budget(run, policy, 6)
    assert can_ext_at_cap is False
