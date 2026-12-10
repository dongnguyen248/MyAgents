"""Approval-gate state helpers shared by the service mixins.

Pure functions over a run and its current step: the queries mixin
uses them to label a run's status, the driver mixin to decide
whether a run is parked for a person. They live outside the mixins
so neither class grows with Phase 12's mode resolution.
"""

from __future__ import annotations

from typing import Any

from asf.agents._shared.security import redact_text
from asf.approval.mode import approval_overrides_from_context, resolve_approval_mode
from asf.orchestrator.ci_escalation import CI_ESCALATED_STAGE
from asf.orchestrator.code_loop import TEST_ESCALATED_STAGE
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_diagnostics import build_fix_diagnostics
from asf.orchestrator.handoff_report import attach_escalation_handoff
from asf.orchestrator.preflight_port import PROVIDER_UNREACHABLE
from asf.workflow.definition import WorkflowStepDef

__all__ = [
    "ai_review_waiting",
    "approval_mode_of",
    "approval_view_fields",
    "ci_history_field",
    "escalation_detail",
    "escalation_waiting",
    "is_human_wait",
    "project_approval_fields",
    "review_status",
]

_APPROVAL_VIEW_KEYS = (
    "approvalChannel",
    "approvalMode",
    "approvalMaxRevisions",
    "approvalOnExhausted",
)


def project_approval_fields(profile: Any) -> dict[str, Any]:
    """The approval fields of a normalized project profile, for list views."""
    fields = {key: profile[key] for key in _APPROVAL_VIEW_KEYS}
    if "approvalPolicyVersion" in profile:
        fields["approvalPolicyVersion"] = profile["approvalPolicyVersion"]
    return fields


_OPEN_STATUSES = ("NEW", "STILL_OPEN")


def approval_mode_of(run: WorkflowExecution, step: WorkflowStepDef | None) -> str | None:
    """The resolved approval mode of the run's current gated step."""
    if step is None:
        return None
    overrides = approval_overrides_from_context(run.context)
    return resolve_approval_mode(step, overrides).mode


def review_status(run: WorkflowExecution, step: WorkflowStepDef | None) -> str:
    """The workflow status of a run parked at an approval gate."""
    return "AI_REVIEWING" if approval_mode_of(run, step) == "ai" else "WAITING_APPROVAL"


def approval_view_fields(
    run: WorkflowExecution, request: Any, step: WorkflowStepDef | None
) -> dict[str, Any]:
    """The Phase 12 fields of an approval view: run link, addressees, mode.

    The dashboard groups pending approvals by these fields:
    human-mode gates need a person; ai-mode gates are listed for
    oversight (a human may still override them).
    """
    fields: dict[str, Any] = {
        "workflowId": run.id,
        "reviewers": list(request.reviewers),
    }
    mode = approval_mode_of(run, step)
    if mode is not None:
        fields["mode"] = mode
    return fields


def ai_review_waiting(
    run: WorkflowExecution, step: WorkflowStepDef | None, waiting: dict[str, Any]
) -> dict[str, Any]:
    """Fill the waiting block for a run inside the AI review loop."""
    waiting["kind"] = "AI_REVIEW"
    waiting["suggestedActions"] = ["approve", "reject", "cancel"]
    if step is None:
        waiting["reason"] = "AI review in progress"
        return waiting
    resolved = resolve_approval_mode(step, approval_overrides_from_context(run.context))
    current = run.state.revisions.get(step.id, 0) + 1
    step_cap = step.max_revisions
    cap = resolved.max_revisions if step_cap is None else min(resolved.max_revisions, step_cap)
    waiting["stage"] = step.stage
    waiting["round"] = current
    waiting["maxRounds"] = cap
    waiting["reason"] = f"AI review of {step.name} in progress (round {current} of {cap})"
    for obs in reversed(run.observations):
        event = obs.event
        if event is None or event.event_type != "AI_REVIEW_STARTED":
            continue
        if event.metadata.get("stepId") == step.id:
            waiting["since"] = event.timestamp.isoformat()
            break
    return waiting


def _escalation_reason(run: WorkflowExecution) -> str | None:
    for obs in reversed(run.observations):
        event = obs.event
        if event is not None and event.event_type == "WORKFLOW_ESCALATED":
            raw = event.metadata.get("reason")
            return raw if isinstance(raw, str) else None
    return None


def _escalation_cause(event: Any, waiting: dict[str, Any]) -> None:
    """Copy the failure cause an escalation event carries (a reviewer
    failure's error code and redacted message, plus the provider's
    own message when the failure came from a provider call) into
    the waiting block, so the panel can name why the reviewer
    failed."""
    code = event.metadata.get("errorCode")
    if isinstance(code, str):
        waiting["errorCode"] = code
    message = event.metadata.get("errorMessage")
    if isinstance(message, str):
        waiting["errorMessage"] = message
    provider = event.metadata.get("providerMessage")
    if isinstance(provider, str):
        waiting["providerMessage"] = provider


def _latest_review(run: WorkflowExecution, stage: str) -> Any:
    latest: Any = None
    for artifact in run.artifact_history.values():
        if artifact.type != "ARTIFACT_REVIEW":
            continue
        if artifact.metadata.get("stage") != stage:
            continue
        if latest is None or artifact.metadata.get("round", 0) > latest.metadata.get("round", 0):
            latest = artifact
    return latest


def _open_blockers(review_artifact: Any) -> int:
    if review_artifact is None:
        return 0
    content = review_artifact.content
    review = content.get("review") if isinstance(content, dict) else None
    findings = review.get("findings") if isinstance(review, dict) else None
    if not isinstance(findings, list):
        return 0
    return sum(
        1
        for finding in findings
        if isinstance(finding, dict)
        and finding.get("severity") == "BLOCKER"
        and finding.get("status") in _OPEN_STATUSES
    )


def escalation_detail(
    run: WorkflowExecution, step: WorkflowStepDef | None
) -> tuple[str | None, int]:
    """The escalation reason and open blocker count for an escalated run.

    The reason rides on the WORKFLOW_ESCALATED event (AI review
    escalations carry MAX_REVISIONS / NO_PROGRESS / REVIEWER_FAILED
    / BUDGET); the blocker count comes from the latest review
    artifact of the escalated step, counting findings that are
    still open at BLOCKER severity.
    """
    reason = _escalation_reason(run)
    if step is None:
        return reason, 0
    latest = _latest_review(run, step.stage.lower())
    return reason, _open_blockers(latest)


def _latest_escalation_event(run: WorkflowExecution) -> Any:
    return next(
        (
            obs.event
            for obs in reversed(run.observations)
            if obs.event is not None and obs.event.event_type == "WORKFLOW_ESCALATED"
        ),
        None,
    )


def _env_cause(escalated: Any) -> str | None:
    """The escalation message when the model provider never answered.

    Missing modules keep their own stop (fix the env, then Retest or
    replace the test commands); a provider that was simply down has no
    artifact and no test command to reason about, so this is the only
    cause that reshapes the escalated waiting block.
    """
    if escalated is None:
        return None
    if str(escalated.metadata.get("reason") or "") != PROVIDER_UNREACHABLE:
        return None
    return str(escalated.message or "").strip() or None


def _provider_stop(cause: str | None, waiting: dict[str, Any]) -> None:
    """A dead provider has no fix budget to spend and nothing to approve."""
    if cause is None:
        return
    waiting["budget"] = None
    waiting["reason"] = f"{cause} — fix the environment, then Retest"
    waiting["suggestedActions"] = ["retest", "cancel"]


def escalation_waiting(
    run: WorkflowExecution,
    step: WorkflowStepDef | None,
    waiting: dict[str, Any],
    budget: dict[str, int],
) -> dict[str, Any]:
    """Fill the waiting block for an escalated run."""
    waiting["kind"] = "ESCALATED"
    waiting["budget"] = budget
    waiting["suggestedActions"] = ["resume", "cancel"]
    waiting["reason"] = (
        f"Escalated — fix budget used ({budget['used']}/{budget['max']}), needs operator"
    )
    escalated = _latest_escalation_event(run)
    if escalated is not None:
        waiting["since"] = escalated.timestamp.isoformat()
        waiting["reason"] = escalated.message
        _escalation_cause(escalated, waiting)
        for src_key in ("missingModules", "interpreter", "interpreterSource"):
            if escalated.metadata.get(src_key):
                waiting[src_key] = escalated.metadata[src_key]
        if escalated.metadata.get("hostPort"):
            waiting["hostPort"] = _sanitize_host_port(escalated.metadata["hostPort"])
    reason, open_blockers = escalation_detail(run, step)
    waiting["escalationReason"], waiting["openBlockers"] = reason, open_blockers
    if (fix_diag := build_fix_diagnostics(run, reason)) is not None:
        waiting["fixDiagnostics"] = fix_diag
    attach_escalation_handoff(run, waiting)
    _finalise_actions(run, step, waiting)
    _provider_stop(_env_cause(escalated), waiting)
    return waiting


def _sanitize_host_port(raw: Any) -> str:
    from urllib.parse import urlparse

    text = str(raw).strip()
    if "://" in text:
        parsed = urlparse(text)
        if parsed.hostname:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            return f"{parsed.hostname}:{port}"
    return text.split("?", 1)[0].split("@")[-1]


def _finalise_actions(
    run: WorkflowExecution, step: WorkflowStepDef | None, waiting: dict[str, Any]
) -> None:
    if step is not None and step.requires_approval:
        waiting["suggestedActions"] = ["resume", "approve", "cancel"]
    if run.state.stage == TEST_ESCALATED_STAGE:
        _test_stop_waiting(run, waiting)
    if run.state.stage == CI_ESCALATED_STAGE:
        _ci_stop_waiting(run, waiting)


_CI_RAW_LOG_CAP = 4000


def _ci_stop_waiting(run: WorkflowExecution, waiting: dict[str, Any]) -> None:
    waiting["budget"] = None
    actions = ["retrigger_ci", "recheck_ci"]
    if "CODE" in run.artifacts:
        actions.append("send_to_fix")
    actions.append("cancel")
    waiting["suggestedActions"] = actions
    report = _extract_ci_report_view(run)
    if report is not None:
        waiting["ciReport"] = report


def _redact_ci_jobs(raw_jobs: Any) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for raw_job in raw_jobs or []:
        if not isinstance(raw_job, dict):
            continue
        job = dict(raw_job)
        if isinstance(job.get("logTail"), str):
            job["logTail"] = redact_text(job["logTail"])[-_CI_RAW_LOG_CAP:]
        jobs.append(job)
    return jobs


def _safe_ci_evidence(report: dict[str, Any]) -> list[str]:
    raw_evidence = report.get("evidence")
    if not isinstance(raw_evidence, list):
        return []
    return [redact_text(str(e)) for e in raw_evidence]


def _extract_ci_report_view(run: WorkflowExecution) -> dict[str, Any] | None:
    art = run.artifacts.get("CI_REPORT")
    content = art.content if art is not None and isinstance(art.content, dict) else None
    report = content.get("report") if isinstance(content, dict) else None
    if not isinstance(report, dict):
        return None
    raw_checks = report.get("checks")
    return {
        "commitSha": str(report.get("commitSha") or ""),
        "pipelineUrl": str(report.get("pipelineUrl") or ""),
        "classification": str(report.get("classification") or "UNKNOWN"),
        "classificationReason": redact_text(str(report.get("classificationReason") or "")),
        "evidence": _safe_ci_evidence(report),
        "logsUnavailable": bool(report.get("logsUnavailable")),
        "checks": list(raw_checks) if isinstance(raw_checks, list) else [],
        "failedJobs": _redact_ci_jobs(report.get("failedJobs")),
    }


def _test_stop_waiting(run: WorkflowExecution, waiting: dict[str, Any]) -> None:
    """A test stop (NO_TESTS, ENV_FAILURE, TEST_TIMEOUT) is decided on test commands or retest."""
    waiting["budget"] = None
    reason = waiting.get("escalationReason")
    if reason in ("ENV_FAILURE", "TEST_TIMEOUT", "COMMAND_TIMEOUT"):
        waiting["suggestedActions"] = ["resume", "replace_test_commands", "cancel"]
    else:
        waiting["suggestedActions"] = ["skip_tests", "replace_test_commands", "cancel"]
    waiting["testCommands"] = _baked_test_commands(run)


def _baked_test_commands(run: WorkflowExecution) -> list[Any]:
    project = run.context.get("project")
    if not isinstance(project, dict):
        return []
    commands = project.get("testCommands")
    if not isinstance(commands, list):
        return []
    baked: list[Any] = []
    for entry in commands:
        if isinstance(entry, list):
            baked.append([redact_text(str(arg)) for arg in entry])
        elif isinstance(entry, dict) and isinstance(entry.get("argv"), list):
            item = dict(entry)
            item["argv"] = [redact_text(str(arg)) for arg in entry["argv"]]
            baked.append(item)
    return baked


def is_human_wait(run: WorkflowExecution, step: WorkflowStepDef | None) -> bool:
    """Parked for a person: at an approval gate a human must decide.

    AI-mode review stages are not human waits (the review loop
    decides), and neither are escalations or retry backoffs —
    those have their own owners (operator, scheduler).
    """
    return (
        step is not None
        and step.requires_approval
        and run.state.stage == f"{step.stage}_REVIEW"
        and approval_mode_of(run, step) != "ai"
    )


def test_progress_field(run: WorkflowExecution, status: str) -> dict[str, Any]:
    if status != "RUNNING" or run.state.stage != "TESTING":
        return {}
    for obs in reversed(run.observations):
        ev = obs.event
        if ev is not None and ev.event_type == "TEST_PROGRESS" and ev.metadata:
            return {"testProgress": dict(ev.metadata)}
    return {}


def test_selection_field(run: WorkflowExecution) -> dict[str, Any]:
    art = run.artifacts.get("TEST_REPORT")
    content = art.content if art is not None and isinstance(art.content, dict) else None
    report = content.get("report") if isinstance(content, dict) else None
    if not isinstance(report, dict) or "selection" not in report:
        return {}
    info: dict[str, Any] = {
        "mode": report.get("selection"),
        "reasons": list(report.get("selectionReasons") or []),
        "selectedFiles": list(report.get("selectedFiles") or []),
        "scopedWithoutFull": bool(report.get("scopedWithoutFull")),
    }
    if report.get("warnings"):
        info["warnings"] = list(report["warnings"])
    return {"testSelection": info}


def ci_history_field(run: WorkflowExecution) -> dict[str, Any]:
    """Return bounded CI failure history entries for workflow detail views."""
    history = run.context.get("_ciHistory")
    if not isinstance(history, list) or not history:
        return {}
    return {"ciHistory": list(history)}
