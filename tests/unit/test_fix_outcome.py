from __future__ import annotations

from datetime import UTC, datetime

from asf.contracts.models import Artifact
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.failure_fingerprint import FailureFingerprint
from asf.orchestrator.fix_attempt_history import build_attempt_history_records
from asf.orchestrator.fix_outcome import (
    OUTCOME_PROGRESS,
    OUTCOME_REGRESSION,
    OUTCOME_STALLED,
    OUTCOME_UNKNOWN,
    FixAttemptEntry,
    best_code_snapshot_ref,
    classify_fix_outcome,
    record_fix_attempt,
)
from asf.state_machine.machine import RunState


def _fp(
    fp: str,
    *,
    failed: int | None,
    tests: tuple[str, ...],
    stage: str = "unit_assertion",
    fallback: bool = False,
) -> FailureFingerprint:
    return FailureFingerprint(
        fingerprint=fp,
        passed_count=5,
        failed_count=failed,
        failing_tests=tests,
        failure_stage=stage,
        runner="pytest",
        is_fallback=fallback,
    )


def test_classify_fix_outcome_precedence_and_edge_cases() -> None:
    prev = _fp("aaa", failed=3, tests=("t1", "t2", "t3"))

    # Reduced old failures (3 -> 2) BUT introduced new failing test t4 -> REGRESSION wins
    curr_reg = _fp("bbb", failed=2, tests=("t1", "t4"))
    assert classify_fix_outcome(prev, curr_reg) == OUTCOME_REGRESSION

    # Same fingerprint -> STALLED
    curr_stall = _fp("aaa", failed=3, tests=("t1", "t2", "t3"))
    assert classify_fix_outcome(prev, curr_stall) == OUTCOME_STALLED

    # Strict subset / lower count -> PROGRESS
    curr_prog = _fp("ccc", failed=1, tests=("t1",))
    assert classify_fix_outcome(prev, curr_prog) == OUTCOME_PROGRESS

    # Stage progression from compile_or_collect -> unit_assertion -> PROGRESS
    prev_compile = _fp("c1", failed=1, tests=(), stage="compile_or_collect")
    curr_unit = _fp("u1", failed=1, tests=(), stage="unit_assertion")
    assert classify_fix_outcome(prev_compile, curr_unit) == OUTCOME_PROGRESS

    # Fallback unknown runner: same fp -> STALLED, different fp -> UNKNOWN (not PROGRESS/REGRESSION)
    fb1 = _fp("f1", failed=None, tests=(), fallback=True)
    fb2 = _fp("f2", failed=None, tests=(), fallback=True)
    assert classify_fix_outcome(fb1, fb1) == OUTCOME_STALLED
    assert classify_fix_outcome(fb1, fb2) == OUTCOME_UNKNOWN


def test_record_fix_attempt_and_merge_with_attempt_history() -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    code1 = Artifact(
        id="code-1",
        type="CODE",
        name="CODE.json",
        version="1",
        created_by="agent-implement",
        created_at=now,
        content={
            "changeSet": {"changes": [{"path": "a.py", "operation": "modify", "content": "x"}]}
        },
    )
    code2 = Artifact(
        id="code-2",
        type="CODE",
        name="CODE.json",
        version="2",
        created_by="agent-fix",
        created_at=now,
        content={
            "changeSet": {"changes": [{"path": "a.py", "operation": "modify", "content": "y"}]}
        },
    )
    run = WorkflowExecution(
        id="run-1",
        task_id="task-1",
        project_id="proj-1",
        state=RunState(stage="CODE_FIX", revisions={"__code_fix": 1}),
        started_at=now,
        updated_at=now,
    )
    run.artifact_history[code1.id] = code1
    run.artifact_history[code2.id] = code2
    run.artifacts["CODE"] = code2

    record_fix_attempt(
        run,
        FixAttemptEntry(
            attempt_number=1,
            timestamp=now.isoformat(),
            model="GPT-5.4",
            failing_tests_before=("t1", "t2"),
            analysis_summary="Fixed null check",
            modified_files=("a.py",),
            passed_after=9,
            failed_after=1,
            failing_tests_after=("t2",),
            fingerprint="fp-1",
            outcome=OUTCOME_PROGRESS,
            code_artifact_id="code-1",
            code_version="1",
        ),
    )
    assert best_code_snapshot_ref(run.context["_fixAttempts"]) == "code-1"
    merged = build_attempt_history_records(run)
    assert len(merged) == 1
    assert merged[0]["outcome"] == OUTCOME_PROGRESS
    assert merged[0]["analysis_summary"] == "Fixed null check"
