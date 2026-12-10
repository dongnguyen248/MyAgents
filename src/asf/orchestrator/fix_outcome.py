"""Fix outcome classification (PROGRESS/STALLED/REGRESSION) and structured attempt history."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.failure_fingerprint import FAILURE_STAGE_ORDER, FailureFingerprint

__all__ = [
    "FixAttemptEntry",
    "OUTCOME_PROGRESS",
    "OUTCOME_REGRESSION",
    "OUTCOME_STALLED",
    "OUTCOME_UNKNOWN",
    "best_code_snapshot_ref",
    "classify_fix_outcome",
    "record_fix_attempt",
]

OUTCOME_PROGRESS = "PROGRESS"
OUTCOME_STALLED = "STALLED"
OUTCOME_REGRESSION = "REGRESSION"
OUTCOME_UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class FixAttemptEntry:
    attempt_number: int
    timestamp: str
    model: str
    failing_tests_before: tuple[str, ...]
    analysis_summary: str
    modified_files: tuple[str, ...]
    passed_after: int | None
    failed_after: int | None
    failing_tests_after: tuple[str, ...]
    fingerprint: str
    outcome: str
    triage_class: str = "CODE_BUG"
    rollback_note: str = ""
    best_code_snapshot_ref: str = ""
    code_artifact_id: str = ""
    code_version: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_number": self.attempt_number,
            "timestamp": self.timestamp,
            "model": self.model,
            "failing_tests_before": list(self.failing_tests_before),
            "analysis_summary": self.analysis_summary,
            "modified_files": list(self.modified_files),
            "passed_after": self.passed_after,
            "failed_after": self.failed_after,
            "failing_tests_after": list(self.failing_tests_after),
            "fingerprint": self.fingerprint,
            "outcome": self.outcome,
            "triage_class": self.triage_class,
            "rollback_note": self.rollback_note,
            "best_code_snapshot_ref": self.best_code_snapshot_ref,
            "code_artifact_id": self.code_artifact_id,
            "code_version": self.code_version,
        }


def _has_regression(prev: FailureFingerprint, curr: FailureFingerprint) -> bool:
    if (
        prev.failing_tests
        and curr.failing_tests
        and (set(curr.failing_tests) - set(prev.failing_tests))
    ):
        return True
    if prev.failed_count is not None and curr.failed_count is not None:
        return curr.failed_count > prev.failed_count
    return False


def _has_progress(prev: FailureFingerprint, curr: FailureFingerprint) -> bool:
    if (
        prev.failed_count is not None
        and curr.failed_count is not None
        and curr.failed_count < prev.failed_count
    ):
        return True
    if (
        prev.failing_tests
        and curr.failing_tests
        and set(curr.failing_tests) < set(prev.failing_tests)
    ):
        return True
    prev_rank = FAILURE_STAGE_ORDER.get(prev.failure_stage, 0)
    curr_rank = FAILURE_STAGE_ORDER.get(curr.failure_stage, 0)
    return prev_rank > 0 and curr_rank > prev_rank


def classify_fix_outcome(prev: FailureFingerprint, curr: FailureFingerprint) -> str:
    """Classify a fix attempt outcome with precedence: REGRESSION > STALLED > PROGRESS.

    Fallback/unparsed reports with missing counts only match STALLED by fingerprint
    and otherwise return UNKNOWN instead of guessing PROGRESS or REGRESSION.
    """
    if _has_regression(prev, curr):
        return OUTCOME_REGRESSION
    if curr.fingerprint == prev.fingerprint:
        return OUTCOME_STALLED
    if prev.is_fallback or curr.is_fallback:
        return OUTCOME_UNKNOWN
    if _has_progress(prev, curr):
        return OUTCOME_PROGRESS
    return OUTCOME_UNKNOWN


def best_code_snapshot_ref(attempts: Sequence[Mapping[str, Any]]) -> str:
    """Return code_artifact_id with fewest failed_after (tie-breaker: newest)."""
    best_id = ""
    best_key: tuple[int, int] | None = None
    for idx, entry in enumerate(attempts):
        if entry.get("outcome") == OUTCOME_REGRESSION:
            continue
        code_id = str(entry.get("code_artifact_id") or "").strip()
        failed = entry.get("failed_after")
        if not code_id or not isinstance(failed, int):
            continue
        key = (failed, -idx)
        if best_key is None or key < best_key:
            best_key = key
            best_id = code_id
    return best_id


def record_fix_attempt(run: WorkflowExecution, entry: FixAttemptEntry) -> dict[str, Any]:
    """Append a structured FixAttemptEntry into run.context['_fixAttempts']."""
    raw = run.context.get("_fixAttempts")
    attempts: list[dict[str, Any]] = list(raw) if isinstance(raw, list) else []
    data = entry.to_dict()
    attempts.append(data)
    if not data["best_code_snapshot_ref"]:
        data["best_code_snapshot_ref"] = best_code_snapshot_ref(attempts)
    run.context["_fixAttempts"] = attempts
    return data
