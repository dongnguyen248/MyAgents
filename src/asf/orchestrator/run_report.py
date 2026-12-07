"""Persisted versioned What / Why / How / Risk reports for terminal runs."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from asf.agents._shared.security import redact_text
from asf.common.constants.workflow import (
    DEFAULT_WORKFLOW_PROFILE,
    QUICK_PROFILES,
    WORKFLOW_PROFILE_QUICK,
)
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import StageKind, kind_of

if TYPE_CHECKING:
    from asf.workflow.definition import WorkflowDefinition

logger = logging.getLogger(__name__)

REPORT_VERSION = 1
_PYTEST_NO_TESTS_EXIT_CODE = 5
_TERMINAL_KINDS = (
    StageKind.COMPLETED,
    StageKind.FAILED,
    StageKind.CANCELLED,
    StageKind.BLOCKED,
)


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _redact_value(v) for k, v in value.items()}
    return value


def _safe_str(value: Any, fallback: str = "") -> str:
    if not isinstance(value, str) or not value.strip():
        return fallback
    return redact_text(value.strip())


def _requested_work(run: WorkflowExecution) -> str:
    spec_in = run.inputs.get("spec") if isinstance(run.inputs, dict) else None
    if isinstance(spec_in, dict):
        req = spec_in.get("requirement") or spec_in.get("title")
        if isinstance(req, str) and req.strip():
            return _safe_str(req[:300])
    return f"Task {run.task_id}"


def _extract_written_files(mapping: Any) -> list[str]:
    if not isinstance(mapping, dict):
        return []
    written = mapping.get("filesWritten") or mapping.get("changedFiles")
    if not isinstance(written, list):
        return []
    return [str(p) for p in written if isinstance(p, str)]


def _changed_files(run: WorkflowExecution) -> list[str]:
    files: list[str] = []
    for result in run.results:
        files.extend(_extract_written_files(result.output))
    for artifact in run.artifacts.values():
        files.extend(_extract_written_files(artifact.metadata))
    return sorted(dict.fromkeys(files))


def _review_results(run: WorkflowExecution) -> list[dict[str, Any]]:
    reviews: list[dict[str, Any]] = []
    for artifact in run.artifact_history.values():
        if artifact.type != "ARTIFACT_REVIEW":
            continue
        meta = artifact.metadata if isinstance(artifact.metadata, dict) else {}
        reviews.append(
            {
                "stage": meta.get("stage"),
                "round": meta.get("round"),
                "verdict": meta.get("verdict"),
                "findingCounts": meta.get("findingCounts"),
            }
        )
    return reviews


def _test_verdict(run: WorkflowExecution) -> str:
    if "TEST_REPORT" not in run.artifacts:
        return "NOT_RUN"
    content = run.artifacts["TEST_REPORT"].content
    report = content.get("report") if isinstance(content, dict) else None
    if not isinstance(report, dict):
        return "MALFORMED"
    verdict = report.get("verdict")
    if verdict in ("PASS", "FAIL", "NO_TESTS", "TIMEOUT"):
        return str(verdict)
    return "MALFORMED"


def _verification_summary(run: WorkflowExecution) -> list[dict[str, str]]:
    if "TEST_REPORT" not in run.artifacts:
        return [{"check": "tests", "outcome": "Not run (no TEST_REPORT artifact recorded)"}]
    content = run.artifacts["TEST_REPORT"].content
    report = content.get("report") if isinstance(content, dict) else None
    if not isinstance(report, dict) or report.get("verdict") not in (
        "PASS",
        "FAIL",
        "NO_TESTS",
        "TIMEOUT",
    ):
        return [{"check": "tests", "outcome": "MALFORMED (invalid TEST_REPORT structure)"}]
    commands = report.get("commands")
    if not isinstance(commands, list) or not commands:
        return [{"check": "tests", "outcome": _safe_str(str(report["verdict"]))}]
    return [_format_command_entry(item, str(report["verdict"])) for item in commands]


def _format_command_entry(item: Any, fallback_verdict: str) -> dict[str, str]:
    if not isinstance(item, dict):
        return {"check": "command", "outcome": f"MALFORMED ({fallback_verdict})"}
    argv = item.get("argv")
    cmd = " ".join(str(a) for a in argv) if isinstance(argv, list) and argv else "command"
    return {"check": _safe_str(cmd), "outcome": _command_outcome_label(item, fallback_verdict)}


def _command_outcome_label(item: dict[str, Any], fallback_verdict: str) -> str:
    if item.get("skipped") is True:
        return "SKIPPED"
    if item.get("timedOut") is True:
        return "TIMEOUT"
    exit_code = item.get("exitCode")
    if exit_code == 0:
        return "PASS (exit 0)"
    if isinstance(exit_code, int):
        label = (
            "NO_TESTS"
            if fallback_verdict == "NO_TESTS" and exit_code == _PYTEST_NO_TESTS_EXIT_CODE
            else "FAIL"
        )
        return f"{label} (exit {exit_code})"
    return "MALFORMED (missing exitCode)"


def _why_section(run: WorkflowExecution) -> str:
    if run.blocked_reason:
        msg = _safe_str(run.errors[-1].message) if run.errors else ""
        return (
            f"Blocked ({run.blocked_reason}): {msg}" if msg else f"Blocked ({run.blocked_reason})"
        )
    if run.errors:
        return f"{run.errors[-1].code}: {_safe_str(run.errors[-1].message)}"
    if run.state.stage == "CANCELLED":
        return "Run was cancelled before completion."
    return "Workflow completed all configured stages."


def _completed_risk_note(verdict: str) -> str:
    if verdict == "PASS":
        return "None reported beyond recorded review findings."
    if verdict == "FAIL":
        return "Recorded test verification FAILED; do not treat this run as verified."
    if verdict == "NO_TESTS":
        return "Test command ran but collected no tests (NO_TESTS)."
    if verdict == "TIMEOUT":
        return "Test command timed out before completing (TIMEOUT)."
    if verdict == "MALFORMED":
        return "TEST_REPORT artifact is malformed; test verification is unconfirmed."
    return "No TEST_REPORT artifact recorded for this run."


def _risk_section(run: WorkflowExecution) -> dict[str, str]:
    status = run.state.stage
    test_verdict = _test_verdict(run)
    sec_note = "Run outputs redacted; no automated security scan result recorded in run artifacts."
    rollback_note = (
        "Run again creates a new execution under current policy without undoing "
        "repository/workspace changes; manual revert is required if changes were applied."
    )
    if status == "COMPLETED":
        return {
            "remainingRisks": _completed_risk_note(test_verdict),
            "securityImpact": sec_note,
            "blastRadius": f"Scoped to task {run.task_id} ({len(run.artifacts)} artifact(s)).",
            "rollback": rollback_note,
            "requiredOperatorActions": (
                "Investigate failing tests." if test_verdict == "FAIL" else "None."
            ),
        }
    return {
        "remainingRisks": f"Run ended in {status}; downstream stages did not complete.",
        "securityImpact": sec_note,
        "blastRadius": f"Scoped to task {run.task_id}; partial artifacts preserved.",
        "rollback": rollback_note,
        "requiredOperatorActions": (
            f"Resolve {run.blocked_reason}" if run.blocked_reason else "Review failure details."
        ),
    }


def _what_section(run: WorkflowExecution, definition: WorkflowDefinition | None) -> dict[str, Any]:
    produced = sorted(run.artifacts.keys())
    expected = (
        [k for step in definition.steps for k in step.produces] if definition is not None else []
    )
    missing = [kind for kind in expected if kind not in run.artifacts]
    return {
        "requestedWork": _requested_work(run),
        "completedWork": produced,
        "missingWork": missing,
        "finalStatus": run.state.stage,
    }


def _is_model_call(res: Any) -> bool:
    if res.agent_id.startswith("action:") or res.agent_id == "agent-test":
        return False
    return not (isinstance(res.output, dict) and bool(res.output.get("skipped")))


def _is_review_skipped(run: WorkflowExecution, profile: str) -> bool:
    if profile == WORKFLOW_PROFILE_QUICK:
        return True
    return any(
        res.agent_id == "agent-review"
        and isinstance(res.output, dict)
        and bool(res.output.get("skipped"))
        for res in run.results
    )


def build_run_telemetry(run: WorkflowExecution) -> dict[str, Any]:
    """Compute measurable efficiency telemetry for a workflow run."""
    ctx = run.context if isinstance(run.context, dict) else {}
    profile = str(ctx.get("workflowProfile") or DEFAULT_WORKFLOW_PROFILE)
    delivery = ctx.get("deliveryMode")
    end_time = run.finished_at or run.updated_at
    duration = max(0.0, round((end_time - run.started_at).total_seconds(), 3))
    return {
        "workflowProfile": profile,
        "deliveryMode": delivery if isinstance(delivery, str) else None,
        "totalModelCalls": sum(1 for res in run.results if _is_model_call(res)),
        "planningSkipped": profile in QUICK_PROFILES,
        "reviewSkipped": _is_review_skipped(run, profile),
        "durationSeconds": duration,
    }


def build_run_report(
    run: WorkflowExecution,
    definition: WorkflowDefinition | None = None,
    *,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """Build a versioned, secret-redacted What / Why / How / Risk report from run evidence."""
    raw = {
        "version": REPORT_VERSION,
        "runId": run.id,
        "taskId": run.task_id,
        "projectId": run.project_id,
        "status": run.state.stage,
        "blockedReason": run.blocked_reason,
        "generatedAt": (generated_at or run.updated_at).isoformat(),
        "finishedAt": run.finished_at.isoformat() if run.finished_at else None,
        "telemetry": build_run_telemetry(run),
        "what": _what_section(run, definition),
        "why": _why_section(run),
        "how": {
            "stepsExecuted": len(run.results),
            "changedFiles": _changed_files(run),
            "reviewResults": _review_results(run),
            "verification": _verification_summary(run),
        },
        "risk": _risk_section(run),
    }
    return dict(_redact_value(raw))


def attach_terminal_report(
    graph: Any,
    definition: WorkflowDefinition | None,
    run: WorkflowExecution,
    now: datetime,
) -> None:
    """Attach a terminal run report without ever failing or replaying side effects."""
    if run.report is not None:
        return
    if kind_of(graph, run.state.stage) not in _TERMINAL_KINDS:
        return
    try:
        run.report = build_run_report(run, definition, generated_at=now)
    except Exception as exc:
        logger.warning("Failed to build terminal report for run %s: %s", run.id, exc)


def detail_run_report(
    run: WorkflowExecution,
    definition: WorkflowDefinition | None,
    status: str,
    detail: bool,
) -> dict[str, Any] | None:
    if not detail or status not in ("COMPLETED", "FAILED", "CANCELLED", "BLOCKED"):
        return None
    return run.report or build_run_report(run, definition)


def finalize_terminal_run(
    graph: Any,
    definition: WorkflowDefinition | None,
    run: WorkflowExecution,
    now: datetime,
) -> None:
    """Stamp finished_at and attach terminal report in one call."""
    from asf.orchestrator.ci_push_state import stamp_finished_at

    stamp_finished_at(graph, run, now)
    attach_terminal_report(graph, definition, run, now)
