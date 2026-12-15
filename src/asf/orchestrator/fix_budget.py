"""Dynamic fix budget, stalled early-stop, and regression rollback logic."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from asf.contracts.models import Artifact
from asf.orchestrator.code_loop import FIX_STEP, CodeLoopPolicy
from asf.orchestrator.failure_fingerprint import FailureFingerprint, failure_fingerprint
from asf.orchestrator.fix_diagnostics import _changes_list, previous_test_report
from asf.orchestrator.fix_outcome import (
    OUTCOME_PROGRESS,
    OUTCOME_REGRESSION,
    OUTCOME_STALLED,
    FixAttemptEntry,
    best_code_snapshot_ref,
    classify_fix_outcome,
    record_fix_attempt,
)

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator
    from asf.orchestrator.execution import WorkflowExecution

__all__ = [
    "consecutive_stalled_count",
    "evaluate_test_failure",
    "handle_fix_budget_exhausted",
    "rollback_to_best_code",
    "should_extend_fix_budget",
]


def _seed_initial_baseline(
    run: WorkflowExecution,
    curr_fp: FailureFingerprint,
    code_art: Artifact | None,
) -> None:
    if "_bestCodeBaseline" in run.context or code_art is None:
        return
    run.context["_bestCodeBaseline"] = {
        "code_id": code_art.id,
        "code_version": code_art.version,
        "failed": curr_fp.failed_count,
        "fingerprint": curr_fp.fingerprint,
    }


def _best_snapshot_id(run: WorkflowExecution, attempts: Sequence[Mapping[str, Any]]) -> str:
    best_id = best_code_snapshot_ref(attempts)
    if best_id and best_id in run.artifact_history:
        return best_id
    baseline = run.context.get("_bestCodeBaseline")
    if isinstance(baseline, Mapping):
        cid = str(baseline.get("code_id") or "").strip()
        if cid and cid in run.artifact_history:
            return cid
    return ""


def rollback_to_best_code(
    engine: Orchestrator,
    run: WorkflowExecution,
    attempts: Sequence[Mapping[str, Any]],
    attempt_num: int,
) -> str:
    """Restore run.artifacts['CODE'] to the best non-regressed CODE snapshot."""
    best_id = _best_snapshot_id(run, attempts)
    if not best_id:
        return ""
    best_art = run.artifact_history[best_id].model_copy(deep=True)
    run.artifacts["CODE"] = best_art
    note = (
        f"Attempt {attempt_num} caused REGRESSION and was rolled back to "
        f"CODE v{best_art.version} ({best_id}); do not repeat that approach."
    )
    run.context["_lastRollbackNote"] = note
    run.recovery_notes.append(note)
    engine._event(
        run,
        "WORKFLOW_ROLLBACK",
        note,
        metadata={"rolledBackToCodeId": best_id, "codeVersion": best_art.version},
    )
    return note


def consecutive_stalled_count(attempts: Sequence[Mapping[str, Any]]) -> int:
    count = 0
    for entry in reversed(attempts):
        if entry.get("outcome") == OUTCOME_STALLED:
            count += 1
        else:
            break
    return count


def _last_model_for_fix(run: WorkflowExecution) -> str:
    for res in reversed(run.results):
        if "fix" in res.agent_id:
            model = res.output.get("model") if isinstance(res.output, Mapping) else None
            if isinstance(model, str) and model.strip():
                return model.strip()
    return ""


def _modified_files(code_art: Artifact | None) -> tuple[str, ...]:
    changes = _changes_list(code_art) or []
    return tuple(str(c.get("path")) for c in changes if isinstance(c, Mapping) and c.get("path"))


def _attempt_entry(
    run: WorkflowExecution,
    now_iso: str,
    prev_fp: FailureFingerprint,
    outcome_pair: tuple[FailureFingerprint, str],
) -> FixAttemptEntry:
    curr_fp, outcome = outcome_pair
    code_art = run.artifacts.get("CODE")
    attempt_num = run.state.revisions.get(FIX_STEP, 0)
    return FixAttemptEntry(
        attempt_number=attempt_num,
        timestamp=now_iso,
        model=_last_model_for_fix(run),
        failing_tests_before=prev_fp.failing_tests,
        analysis_summary=str(run.context.pop("_lastFixAnalysis", "") or ""),
        modified_files=_modified_files(code_art),
        passed_after=curr_fp.passed_count,
        failed_after=curr_fp.failed_count,
        failing_tests_after=curr_fp.failing_tests,
        fingerprint=curr_fp.fingerprint,
        outcome=outcome,
        triage_class=str(run.context.get("_lastTriageClass") or "CODE_BUG"),
        code_artifact_id=code_art.id if code_art is not None else "",
        code_version=code_art.version if code_art is not None else "",
    )


def evaluate_test_failure(
    engine: Orchestrator,
    run: WorkflowExecution,
    report: Artifact | None,
    policy: CodeLoopPolicy,
) -> str | None:
    """Record attempt outcome, roll back on REGRESSION, or return early-stop message."""
    curr_fp = failure_fingerprint(report)
    code_art = run.artifacts.get("CODE")
    fix_rev = run.state.revisions.get(FIX_STEP, 0)
    if fix_rev < 1:
        _seed_initial_baseline(run, curr_fp, code_art)
        return None
    prev_report = previous_test_report(run, exclude_id=report.id if report else None)
    if prev_report is None:
        return None
    prev_fp = failure_fingerprint(prev_report)
    outcome = classify_fix_outcome(prev_fp, curr_fp)
    entry = _attempt_entry(run, engine._clock().isoformat(), prev_fp, (curr_fp, outcome))
    recorded = record_fix_attempt(run, entry)
    attempts: list[dict[str, Any]] = list(run.context.get("_fixAttempts") or [])
    if outcome == OUTCOME_REGRESSION and policy.rollback_on_regression:
        note = rollback_to_best_code(engine, run, attempts, fix_rev)
        if note:
            recorded["rollback_note"] = note
            recorded["best_code_snapshot_ref"] = _best_snapshot_id(run, attempts)
            run.context["_fixAttempts"] = attempts
    stalled = consecutive_stalled_count(attempts)
    if stalled >= policy.stalled_stop_after:
        return f"Fix stalled: cùng lỗi {policy.stalled_stop_after} lần liên tiếp"
    return None


def should_extend_fix_budget(
    run: WorkflowExecution,
    policy: CodeLoopPolicy,
    used: int,
) -> tuple[bool, int]:
    """Return (can_extend, effective_hard_cap) when base budget is exhausted."""
    extra = int(run.context.get("_extraFixBudget") or 0)
    hard_cap = max(policy.hard_cap_fixes, policy.max_fixes) + max(extra, 0)
    if used >= hard_cap:
        return False, hard_cap
    attempts = run.context.get("_fixAttempts")
    if not isinstance(attempts, list) or not attempts:
        return False, hard_cap
    last = attempts[-1]
    is_progress = isinstance(last, Mapping) and last.get("outcome") == OUTCOME_PROGRESS
    return is_progress or extra > 0, hard_cap


def handle_fix_budget_exhausted(
    engine: Orchestrator,
    run: WorkflowExecution,
    used: int,
    budget: int,
) -> None:
    """Extend fix budget on PROGRESS up to hard_cap, else emit WORKFLOW_ESCALATED."""
    from asf.orchestrator.code_loop import FIX_STAGE
    from asf.state_machine.machine import RunState

    policy = engine._code_loop or CodeLoopPolicy()
    can_extend, hard_cap = should_extend_fix_budget(run, policy, used)
    if can_extend:
        next_used = used + 1
        run.state = RunState(
            stage=FIX_STAGE,
            revisions={**run.state.revisions, FIX_STEP: next_used},
        )
        engine._event(
            run,
            "CODE_FIX_EXTENDED",
            f"Fix budget extended ({next_used}/{hard_cap}) — making progress",
            metadata={"used": next_used, "hardCap": hard_cap},
        )
        return
    _escalate_exhausted(engine, run, (used, budget, hard_cap))


def _escalate_exhausted(
    engine: Orchestrator,
    run: WorkflowExecution,
    caps: tuple[int, int, int],
) -> None:
    from asf.orchestrator.handoff_report import record_handoff_report

    used, budget, hard_cap = caps
    msg = (
        f"Reached hard cap ({used}/{hard_cap}) — waiting for operator"
        if used >= hard_cap and hard_cap > budget
        else f"Fix budget exhausted ({used}/{budget}) — waiting for operator"
    )
    record_handoff_report(run, msg)
    engine._event(run, "WORKFLOW_ESCALATED", msg)


def escalate_fix_stalled(
    engine: Orchestrator,
    run: WorkflowExecution,
    message: str,
) -> None:
    """Park the run at CODE_FIX_ESCALATED when consecutive fix attempts stall."""
    from asf.agents._shared.security import redact_text
    from asf.orchestrator.code_loop import ESCALATED_STAGE
    from asf.orchestrator.handoff_report import record_handoff_report
    from asf.state_machine.machine import RunState, apply
    from asf.state_machine.triggers import Trigger

    safe_message = redact_text(message)
    if any(s.name == ESCALATED_STAGE for s in engine._graph.stages):
        run.state = RunState(stage=ESCALATED_STAGE, revisions=dict(run.state.revisions))
    else:
        run.state = apply(engine._graph, run.state, Trigger.ESCALATE)
    record_handoff_report(run, safe_message)
    engine._event(run, "WORKFLOW_ESCALATED", safe_message, metadata={"stalled": True})
