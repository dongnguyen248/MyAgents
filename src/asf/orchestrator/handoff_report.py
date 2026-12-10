"""Structured operator handoff report and fix progress summary."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from asf.agents._shared.security import redact_text
from asf.orchestrator.code_loop import FIX_STEP, CodeLoopPolicy
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_outcome import OUTCOME_PROGRESS, OUTCOME_REGRESSION, OUTCOME_STALLED

_MAX_TOP_FILES = 5
_MAX_SIGNATURE_CHARS = 160
_STALL_HIGH_CONFIDENCE = 2


def _attempts_of(run: WorkflowExecution) -> list[Mapping[str, Any]]:
    raw = run.context.get("_fixAttempts")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _consecutive_stalled(attempts: list[Mapping[str, Any]]) -> int:
    count = 0
    for entry in reversed(attempts):
        if entry.get("outcome") != OUTCOME_STALLED:
            break
        count += 1
    return count


def _timeline_item(raw: Mapping[str, Any]) -> dict[str, Any]:
    sig = raw.get("error_signature")
    sig_text = redact_text(str(sig))[:_MAX_SIGNATURE_CHARS] if sig else ""
    note = raw.get("rollback_note")
    analysis = raw.get("analysis_summary")
    return {
        "attempt": int(raw.get("attempt") or 0),
        "timestamp": raw.get("timestamp"),
        "model": raw.get("model"),
        "outcome": str(raw.get("outcome") or "UNKNOWN"),
        "failedBefore": int(raw.get("failed_count_before") or 0),
        "failedAfter": int(raw.get("failed_count_after") or 0),
        "delta": int(raw.get("delta") or 0),
        "errorSignature": sig_text,
        "rollbackNote": redact_text(str(note)) if note else None,
        "analysisSummary": redact_text(str(analysis)) if analysis else None,
    }


def _append_unique(files: list[str], candidate: str) -> None:
    if candidate and candidate not in files and len(files) < _MAX_TOP_FILES:
        files.append(candidate)


def _extract_top_files(run: WorkflowExecution, attempts: list[Mapping[str, Any]]) -> list[str]:
    files: list[str] = []
    for entry in reversed(attempts):
        for test_name in entry.get("failed_tests") or ():
            path_part = str(test_name).split("::", 1)[0].strip()
            if "/" in path_part or "." in path_part:
                _append_unique(files, path_part)
    code_art = run.artifacts.get("CODE")
    if code_art is not None and isinstance(code_art.content, Mapping):
        for path in code_art.content.get("filesTouched") or ():
            _append_unique(files, str(path).strip())
    return files


def _hypothesis_and_confidence(
    run: WorkflowExecution,
    attempts: list[Mapping[str, Any]],
    reason: str,
) -> tuple[str, str]:
    triage_class = str(run.context.get("_lastTriageClass") or "")
    triage_reason = str(run.context.get("_lastTriageReason") or "")
    if triage_class == "SPEC_OR_PLAN_ISSUE":
        detail = redact_text(triage_reason or reason)
        return f"Specification or plan mismatch: {detail}", "high"
    if triage_class == "TEST_ISSUE":
        return "Flaky or non-deterministic test (passed on rerun without code changes).", "high"
    if triage_class == "ENV_ISSUE":
        return f"Test environment or dependency failure: {redact_text(reason)}", "high"
    return _attempt_hypothesis(attempts, reason)


def _attempt_hypothesis(attempts: list[Mapping[str, Any]], reason: str) -> tuple[str, str]:
    stalled = _consecutive_stalled(attempts)
    if stalled >= _STALL_HIGH_CONFIDENCE:
        last_sig = str(attempts[-1].get("error_signature") or "")
        suffix = f" ({redact_text(last_sig)[:_MAX_SIGNATURE_CHARS]})" if last_sig else ""
        return f"Repeated identical failure across {stalled} attempts{suffix}.", "high"
    last_outcome = attempts[-1].get("outcome") if attempts else None
    if last_outcome == OUTCOME_REGRESSION:
        return "Latest fix attempt introduced regressions in previously passing tests.", "medium"
    if last_outcome == OUTCOME_PROGRESS:
        return "Fixes reduced failures but reached the hard fix budget cap.", "medium"
    return redact_text(reason), "low"


def _suggested_next_steps(
    run: WorkflowExecution,
    attempts: list[Mapping[str, Any]],
) -> list[str]:
    triage_class = str(run.context.get("_lastTriageClass") or "")
    if triage_class == "SPEC_OR_PLAN_ISSUE":
        return [
            "Review the failure against SPEC and PLAN requirements.",
            "Rewind to Write plan or Implement with clarified instructions.",
        ]
    if triage_class == "TEST_ISSUE":
        return [
            "Retest to verify stability or skip flaky tests with a documented reason.",
            "Inspect test isolation and shared state.",
        ]
    if attempts and attempts[-1].get("outcome") == OUTCOME_PROGRESS:
        return [
            "Grant extra fix attempts to finish resolving remaining failures.",
            "Provide operator guidance targeting the remaining failing tests.",
        ]
    return [
        "Inspect the failing test output and top impacted files.",
        "Provide operator guidance and grant extra fixes, or rewind to Implement.",
    ]


def _render_markdown(report: Mapping[str, Any]) -> str:
    lines = [
        "## Escalation Handoff Report",
        "",
        f"**Status:** {report['statusSummary']}",
        (
            f"**Root-cause hypothesis ({report['confidence']} confidence):** "
            f"{report['rootCauseHypothesis']}"
        ),
    ]
    if top_files := report.get("topFiles") or []:
        lines.append(f"**Top files:** {', '.join(f'`{f}`' for f in top_files)}")
    if timeline := report.get("attemptsTimeline") or []:
        lines.extend(["", "### Fix Attempts", ""])
        for item in timeline:
            lines.append(
                f"- Attempt #{item['attempt']}: {item['outcome']} "
                f"({item['failedBefore']} -> {item['failedAfter']} failed, "
                f"delta {item['delta']:+d})"
            )
    if steps := report.get("suggestedNextSteps") or []:
        lines.extend(["", "### Suggested Next Steps", ""])
        lines.extend(f"- {step}" for step in steps)
    return "\n".join(lines)


def generate_handoff_report(run: WorkflowExecution, reason: str) -> dict[str, Any]:
    """Build a structured operator handoff report from run context and attempts."""
    attempts = _attempts_of(run)
    timeline = [_timeline_item(item) for item in attempts]
    hypothesis, confidence = _hypothesis_and_confidence(run, attempts, reason)
    report: dict[str, Any] = {
        "statusSummary": f"{redact_text(reason)} ({len(timeline)} fix attempt(s) recorded)",
        "attemptsTimeline": timeline,
        "rootCauseHypothesis": hypothesis,
        "confidence": confidence,
        "topFiles": _extract_top_files(run, attempts),
        "suggestedNextSteps": _suggested_next_steps(run, attempts),
    }
    report["markdown"] = _render_markdown(report)
    return report


def record_handoff_report(run: WorkflowExecution, reason: str) -> dict[str, Any]:
    """Generate and persist the handoff report in run.context."""
    report = generate_handoff_report(run, reason)
    run.context["_handoffReport"] = report
    return report


def fix_progress_of(
    run: WorkflowExecution,
    policy: CodeLoopPolicy | None = None,
) -> dict[str, Any]:
    """Compute live fix-loop progress metrics for API responses."""
    cfg = policy or CodeLoopPolicy()
    used = int(run.state.revisions.get(FIX_STEP, 0))
    extra = max(int(run.context.get("_extraFixBudget") or 0), 0)
    hard_cap = max(cfg.hard_cap_fixes, cfg.max_fixes) + extra
    attempts = _attempts_of(run)
    raw_outcome = attempts[-1].get("outcome") if attempts else None
    effective_max = hard_cap if (used > cfg.max_fixes or extra > 0) else cfg.max_fixes
    return {
        "used": used,
        "baseBudget": cfg.max_fixes,
        "hardCap": hard_cap,
        "extraBudget": extra,
        "effectiveMax": max(effective_max, used),
        "lastOutcome": str(raw_outcome) if raw_outcome else None,
        "stalledCount": _consecutive_stalled(attempts),
        "flakyRerunsUsed": int(run.context.get("_flakyRerunsUsed") or 0),
        "triageClass": run.context.get("_lastTriageClass"),
    }


def fix_loop_fields(
    run: WorkflowExecution,
    policy: CodeLoopPolicy | None = None,
) -> dict[str, Any]:
    """Build workflow-view fields for fix attempts, progress, and handoff report."""
    attempts = _attempts_of(run)
    fields: dict[str, Any] = {
        "fixProgress": fix_progress_of(run, policy),
        "fixAttempts": [dict(item) for item in attempts],
    }
    if isinstance(report := run.context.get("_handoffReport"), Mapping):
        fields["handoffReport"] = dict(report)
    return fields


def attach_escalation_handoff(run: WorkflowExecution, waiting: dict[str, Any]) -> None:
    """Attach handoffReport, fixAttempts, and fixProgress to an escalation waiting block."""
    if isinstance(report := run.context.get("_handoffReport"), Mapping):
        waiting["handoffReport"] = dict(report)
    if attempts := _attempts_of(run):
        waiting["fixAttempts"] = [dict(item) for item in attempts]
    waiting["fixProgress"] = fix_progress_of(run)
