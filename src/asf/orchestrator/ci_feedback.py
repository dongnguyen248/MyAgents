"""CI gate failure feedback router: collect logs, classify, and route (C3)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from asf.agents._shared.security import sanitize_url
from asf.common.constants.errors import ERR_CI_FAILED
from asf.integrations.hosting.ci_logs import (
    collect_failed_job_evidence,
    retrigger_provider_pipeline,
)
from asf.integrations.hosting.ports import HostingError
from asf.orchestrator.ci_escalation import CI_ESCALATED_STAGE
from asf.orchestrator.ci_failure import (
    CiContextFacts,
    CiFailureAnalysis,
    build_ci_report_artifact,
    classify_ci_failure,
)
from asf.orchestrator.code_loop import FIX_STAGE
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.state_transitions import OverrideTransition, apply_override, transition
from asf.state_machine import Trigger, allowed_triggers

if TYPE_CHECKING:
    from asf.orchestrator.ci_push_state import IntegrationContext
    from asf.orchestrator.engine import Orchestrator

_DEFAULT_MAX_CI_FIX_ATTEMPTS = 2
_DEFAULT_MAX_CI_RETRIGGERS = 2
_RETRIGGER_BASE_SECONDS = 30

_SUGGESTED_ACTIONS: dict[str, tuple[str, ...]] = {
    "CODE": ("Inspect CI_REPORT evidence and run Fix agent",),
    "INFRA": ("Retrigger CI pipeline or check runner availability",),
    "FLAKY": ("Retrigger CI pipeline to verify transient failure",),
    "ENV": ("Check CI environment variables, secrets, or runtime version",),
    "CONFIG": ("Inspect workflow configuration (.github/workflows or .gitlab-ci.yml)",),
    "UNKNOWN": ("Inspect pipeline URL and raw CI job logs",),
}


@dataclass(frozen=True)
class _CiFailureCtx:
    sha: str
    branch: str
    pipeline_url: str
    logs_unavailable: bool
    seen_signatures: tuple[str, ...]
    max_fix: int
    max_retriggers: int
    analysis: CiFailureAnalysis
    provider: Any = None
    allow_retrigger: bool = False


def append_fix_reports(run: WorkflowExecution, types: list[str]) -> None:
    """Include CODE_REVIEW, TEST_REPORT and CI_REPORT in FixAgent consumes when present."""
    if "CODE_REVIEW" in run.artifacts:
        types.append("CODE_REVIEW")
    if "TEST_REPORT" in run.artifacts:
        types.append("TEST_REPORT")
    if "CI_REPORT" in run.artifacts:
        types.append("CI_REPORT")


def _ci_settings(run: WorkflowExecution) -> tuple[int, int, bool]:
    project = run.context.get("project")
    ci_cfg = project.get("ci") if isinstance(project, Mapping) else None
    if not isinstance(ci_cfg, Mapping):
        return _DEFAULT_MAX_CI_FIX_ATTEMPTS, _DEFAULT_MAX_CI_RETRIGGERS, False
    max_fix = int(ci_cfg.get("maxCiFixAttempts", _DEFAULT_MAX_CI_FIX_ATTEMPTS))
    max_retrigger = int(ci_cfg.get("maxCiRetriggers", _DEFAULT_MAX_CI_RETRIGGERS))
    allow_retrigger = bool(ci_cfg.get("allowRetrigger", False))
    return max(0, max_fix), max(0, max_retrigger), allow_retrigger


def _changed_paths(run: WorkflowExecution) -> tuple[str, ...]:
    code = run.artifacts.get("CODE")
    if code is None or not isinstance(code.content, Mapping):
        return ()
    cs = code.content.get("changeSet")
    changes = cs.get("changes") if isinstance(cs, Mapping) else None
    if not isinstance(changes, list):
        return ()
    return tuple(str(c.get("path")) for c in changes if isinstance(c, Mapping) and c.get("path"))


def _report_metadata(run: WorkflowExecution) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    code = run.artifacts.get("CODE")
    if code is not None:
        meta["codeArtifactId"] = code.id
        meta["codeVersion"] = code.version
    if run.task_order and 0 <= run.item_index < len(run.task_order):
        meta["taskItemId"] = run.task_order[run.item_index]
    return meta


def _store_ci_report(
    engine: Orchestrator,
    run: WorkflowExecution,
    payload: Mapping[str, Any],
) -> None:
    artifact = build_ci_report_artifact(
        artifact_id=engine._new_id(),
        created_at=engine._now(),
        payload=payload,
        metadata=_report_metadata(run),
    )
    run.artifacts["CI_REPORT"] = artifact
    run.artifact_history[artifact.id] = artifact.model_copy(deep=True)
    report_data = artifact.content.get("report") if isinstance(artifact.content, dict) else {}
    history = list(run.context.get("_ciHistory") or [])
    history.append(
        {
            **(report_data if isinstance(report_data, dict) else {}),
            "timestamp": engine._now().isoformat(),
            "suggestedActions": list(
                _SUGGESTED_ACTIONS.get(str(payload.get("classification")), ())
            ),
        }
    )
    run.context["_ciHistory"] = history


def _escalate_ci_failure(
    engine: Orchestrator,
    run: WorkflowExecution,
    ci_ctx: _CiFailureCtx,
    reason: str,
) -> None:
    analysis = ci_ctx.analysis
    if any(s.name == CI_ESCALATED_STAGE for s in engine._graph.stages):
        apply_override(engine._graph, run, OverrideTransition.CI_FEEDBACK_ESCALATE)
    elif Trigger.ESCALATE.value in allowed_triggers(engine._graph, run.state.stage):
        transition(engine._graph, run, Trigger.ESCALATE)
    else:
        msg = f"CI failed ({analysis.classification}): {reason}"
        engine._fail(run, ERR_CI_FAILED, msg, "INTEGRATION")
        return
    engine._event(
        run,
        "WORKFLOW_ESCALATED",
        f"CI failed ({analysis.classification}): waiting for operator",
        metadata={
            "reason": reason,
            "classification": analysis.classification,
            "pipelineUrl": sanitize_url(ci_ctx.pipeline_url),
            "evidence": list(analysis.evidence[:5]),
            "logsUnavailable": ci_ctx.logs_unavailable,
            "suggestedActions": list(_SUGGESTED_ACTIONS.get(analysis.classification, ())),
        },
    )


def _route_code_failure(
    engine: Orchestrator,
    run: WorkflowExecution,
    ci_ctx: _CiFailureCtx,
) -> None:
    analysis = ci_ctx.analysis
    if analysis.failure_signature in ci_ctx.seen_signatures:
        _escalate_ci_failure(engine, run, ci_ctx, "CI_NO_PROGRESS")
        return
    attempts = int(run.context.get("_ciFixAttempts", 0))
    has_fix = any(s.name == FIX_STAGE for s in engine._graph.stages)
    if attempts < ci_ctx.max_fix and has_fix:
        run.context["_ciFixAttempts"] = attempts + 1
        transition(engine._graph, run, Trigger.CI_FIX)
        engine._event(
            run,
            "CI_FIX_REQUESTED",
            f"CI code failure — routing to Fix ({attempts + 1}/{ci_ctx.max_fix})",
            metadata={
                "classification": analysis.classification,
                "failureSignature": analysis.failure_signature,
                "evidence": list(analysis.evidence[:5]),
            },
        )
        return
    _escalate_ci_failure(engine, run, ci_ctx, "CI_FIX_BUDGET_EXHAUSTED")


def _record_retrigger(
    engine: Orchestrator,
    run: WorkflowExecution,
    ci_ctx: _CiFailureCtx,
    ref: Any,
) -> None:
    retriggers = int(run.context.get("_ciRetriggers", 0)) + 1
    run.context["_ciRetriggers"] = retriggers
    run.retry_at = engine._now() + timedelta(seconds=_RETRIGGER_BASE_SECONDS * retriggers)
    label = ci_ctx.analysis.classification
    url = sanitize_url(str(getattr(ref, "url", "") or ci_ctx.pipeline_url))
    engine._event(
        run,
        "CI_RETRIGGERED",
        f"CI {label} — retriggered ({retriggers}/{ci_ctx.max_retriggers})",
        metadata={
            "operator": "auto",
            "reason": label,
            "classification": label,
            "pipelineId": str(getattr(ref, "id", "") or ""),
            "retryAt": run.retry_at.isoformat(),
            "pipelineUrl": url,
        },
    )


def _route_transient_failure(
    engine: Orchestrator,
    run: WorkflowExecution,
    ci_ctx: _CiFailureCtx,
) -> None:
    label = ci_ctx.analysis.classification
    if not ci_ctx.allow_retrigger:
        _escalate_ci_failure(engine, run, ci_ctx, "CI_RETRIGGER_DISABLED")
        return
    retriggers = int(run.context.get("_ciRetriggers", 0))
    if retriggers >= ci_ctx.max_retriggers or not ci_ctx.sha:
        _escalate_ci_failure(engine, run, ci_ctx, f"CI_{label}")
        return
    try:
        ref = retrigger_provider_pipeline(
            ci_ctx.provider, branch=ci_ctx.branch, commit_sha=ci_ctx.sha
        )
    except HostingError as err:
        reason = "CI_RETRIGGER_FORBIDDEN" if err.status in (401, 403) else f"CI_{label}"
        _escalate_ci_failure(engine, run, ci_ctx, reason)
        return
    if not ref:
        _escalate_ci_failure(engine, run, ci_ctx, f"CI_{label}")
        return
    _record_retrigger(engine, run, ci_ctx, ref)


def _route_failure(
    engine: Orchestrator,
    run: WorkflowExecution,
    ci_ctx: _CiFailureCtx,
) -> None:
    label = ci_ctx.analysis.classification
    if label == "CODE":
        _route_code_failure(engine, run, ci_ctx)
        return
    if label in ("INFRA", "FLAKY"):
        _route_transient_failure(engine, run, ci_ctx)
        return
    _escalate_ci_failure(engine, run, ci_ctx, f"CI_{label}")


def _seen_signatures(run: WorkflowExecution) -> tuple[str, ...]:
    history = list(run.context.get("_ciHistory") or [])
    return tuple(str(h.get("failureSignature") or "") for h in history if h.get("failureSignature"))


def _build_ci_payload(
    sha: str,
    jobs: list[dict[str, Any]],
    analysis: CiFailureAnalysis,
    gate_and_logs: tuple[Any, bool],
) -> tuple[dict[str, Any], str]:
    gate, logs_unavailable = gate_and_logs
    pipeline_url = next((str(j.get("url") or "") for j in jobs if j.get("url")), "")
    checks = [getattr(c, "__dict__", c) for c in (getattr(gate, "checks", ()) or ())]
    payload = {
        "commitSha": sha,
        "pipelineUrl": pipeline_url,
        "checks": checks,
        "failedJobs": jobs,
        "classification": analysis.classification,
        "classificationReason": analysis.reason,
        "evidence": list(analysis.evidence),
        "logsUnavailable": logs_unavailable,
        "failureSignature": analysis.failure_signature,
    }
    return payload, pipeline_url


def _collect_and_classify(
    run: WorkflowExecution,
    provider: Any,
    gate: Any,
) -> tuple[_CiFailureCtx, dict[str, Any]]:
    sha = str(getattr(gate, "commit_sha", None) or run.last_pushed_commit_sha or "")
    branch = run.branch_name or ""
    jobs, logs_unavail = (
        collect_failed_job_evidence(provider, branch=branch, commit_sha=sha) if sha else ([], True)
    )
    seen = _seen_signatures(run)
    facts = CiContextFacts(
        changed_paths=_changed_paths(run),
        gate_code=str(getattr(gate, "code", "") or ""),
        seen_signatures=seen,
        previously_passed=bool(run.ci_verified_commit_sha),
    )
    analysis = classify_ci_failure(jobs, facts)
    payload, pipeline_url = _build_ci_payload(sha, jobs, analysis, (gate, logs_unavail))
    max_fix, max_retrigger, allow_retrigger = _ci_settings(run)
    args = (sha, branch, pipeline_url, logs_unavail, seen, max_fix, max_retrigger)
    return _CiFailureCtx(*args, analysis, provider, allow_retrigger), payload


def handle_ci_gate_failure(
    engine: Orchestrator,
    run: WorkflowExecution,
    ctx: IntegrationContext,
    gate: Any,
) -> None:
    """Collect CI failure evidence, classify, store CI_REPORT, and route the run."""
    ci_ctx, payload = _collect_and_classify(run, ctx.provider, gate)
    _store_ci_report(engine, run, payload)
    _route_failure(engine, run, ci_ctx)
