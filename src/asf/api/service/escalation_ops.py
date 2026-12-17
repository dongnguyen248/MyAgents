"""Escalated-gate operator actions for the commands mixin.

Kept outside ``commands.py`` so the mixin does not grow with the
Phase 12 approve-anyway / resume-guidance surface; the mixin
methods are thin delegates to these functions. Each function
takes the service (the commands mixin) as its first argument and
uses its engine, reviewer identity and drive hooks.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from asf.agents._shared.security import redact_text
from asf.orchestrator.ci_escalation import CI_ESCALATED_STAGE
from asf.orchestrator.code_loop import ESCALATED_STAGE, TEST_ESCALATED_STAGE
from asf.orchestrator.env_failure import classify_test_env_failure_details
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.gate_ops import approve_anyway, deliver_guidance
from asf.orchestrator.preflight_port import PREFLIGHT_ENV_REASONS
from asf.orchestrator.test_ops import (
    SkipRequest,
    TestCommandReplacement,
    replace_test_commands,
    skip_tests,
)
from asf.state_machine.machine import apply
from asf.state_machine.triggers import Trigger


def _latest_escalation_reason(run: WorkflowExecution) -> str:
    for obs in reversed(run.observations):
        ev = obs.event
        if ev is not None and ev.event_type == "WORKFLOW_ESCALATED":
            return str(ev.metadata.get("reason") or "")
    return ""


def _sandbox_python_value(profile: Any) -> str:
    if not isinstance(profile, dict):
        return ""
    cfg = profile.get("configuration")
    if not isinstance(cfg, dict):
        return ""
    return str(cfg.get("sandboxPython") or "")


def list_project_branches_view(service: Any, project_id: str) -> dict[str, Any]:
    """List repository branches for ``project_id``."""
    from collections.abc import Mapping
    from pathlib import Path

    from asf.api.service._shared import ProjectNotFoundError
    from asf.tools.branch_integration import list_project_branches as _list_repo_branches

    if project_id not in service._projects:
        raise ProjectNotFoundError(f"Project '{project_id}' not found")
    profile = getattr(service, "_project_profiles", {}).get(project_id) or {}
    repo = profile.get("repository")
    raw_path = repo.get("path") if isinstance(repo, Mapping) else None
    repo_path = Path(str(raw_path).strip()) if raw_path and str(raw_path).strip() else None
    return _list_repo_branches(project_id, repo_path)


def apply_requested_cancel(service: Any, run_id: str) -> bool:
    """Cancel ``run_id`` if a cancel was requested while driving; return True if cancelled."""
    with service._drive_lock:
        requested = run_id in service._cancel_requested
        service._cancel_requested.discard(run_id)
    if not requested:
        return False
    try:
        service._engine.cancel(run_id)
    except Exception:  # noqa: BLE001
        return False
    service._notify_run_terminal(run_id)
    return True


def refresh_test_configuration(service: Any, run: WorkflowExecution) -> None:
    """Reload safe operational keys from the project YAML and update run context."""
    reload_fn = getattr(service, "_reload_test_configuration", None)
    if not callable(reload_fn):
        return
    profiles = getattr(service, "_project_profiles", {})
    before_py = _sandbox_python_value(profiles.get(run.project_id))
    new_commands = reload_fn(run.project_id)
    after_py = _sandbox_python_value(profiles.get(run.project_id))
    preflight = getattr(service, "_preflight", None)
    if preflight is not None and hasattr(preflight, "invalidate"):
        preflight.invalidate(run.project_id)
    with service._engine._edit(run.id) as edited:
        project_ctx = dict(edited.context.get("project") or {})
        project_ctx["testCommands"] = new_commands
        edited.context["project"] = project_ctx
        if before_py != after_py:
            safe_before = redact_text(before_py)
            safe_after = redact_text(after_py)
            msg = (
                f"config refreshed: sandboxPython from {safe_before or 'unset'} "
                f"to {safe_after or 'unset'}"
            )
            service._engine._event(
                edited,
                "CONFIG_REFRESHED",
                msg,
                metadata={"before": safe_before, "after": safe_after},
            )


__all__ = [
    "EscalationResume",
    "approve_escalated_run",
    "escalated_agent_id",
    "replace_test_commands_run",
    "resume_escalated_run",
    "retest_escalated_run",
    "rewind_escalated_run",
    "skip_tests_run",
]


@dataclass(frozen=True)
class EscalationResume:
    """A resume request for an escalated run."""

    run_id: str
    reason: str
    operator: str = "operator"
    guidance: str | None = None
    extra_fixes: int | None = None


def escalated_agent_id(service: Any, run: WorkflowExecution) -> str | None:
    """The agent that produced the escalated step's artifact."""
    step = service._step_for_stage(run, run.state.stage)
    if step is None or not step.produces:
        return None
    artifact = run.artifacts.get(step.produces[0])
    return artifact.created_by if artifact is not None else None


def _require_escalated(service: Any, run: WorkflowExecution, run_id: str, action: str) -> None:
    if service._stage_kind(run, run.state.stage) != "ESCALATED":
        raise ValueError(
            f"Run '{run_id}' is not escalated (stage {run.state.stage}); "
            f"only an escalated run can be {action}"
        )


def _require_test_stop(service: Any, run: WorkflowExecution, run_id: str, action: str) -> None:
    if run.state.stage != TEST_ESCALATED_STAGE:
        raise ValueError(
            f"Run '{run_id}' is at {run.state.stage}, not {TEST_ESCALATED_STAGE}; "
            f"only a run stopped for a NO_TESTS decision can {action}"
        )


def skip_tests_run(service: Any, request: SkipRequest) -> dict[str, Any] | None:
    """Skip a NO_TESTS run's test step (reason mandatory) and drive on."""
    run = service._operator_target(request.run_id)
    _require_test_stop(service, run, request.run_id, "skip its tests")
    view = service._operator_call(
        "test skip",
        lambda: skip_tests(service._engine, request),
    )
    service._drive_in_background(request.run_id)
    return view


def replace_test_commands_run(
    service: Any, request: TestCommandReplacement
) -> dict[str, Any] | None:
    """Replace a NO_TESTS run's test commands (run-scoped) and retest."""
    run = service._operator_target(request.run_id)
    _require_test_stop(service, run, request.run_id, "replace its test commands")
    view = service._operator_call(
        "test commands replace",
        lambda: replace_test_commands(service._engine, request),
    )
    service._drive_in_background(request.run_id)
    return view


def _deliver_resume_guidance(
    service: Any,
    run: WorkflowExecution,
    agent_id: str | None,
    request: EscalationResume,
) -> None:
    guidance = request.guidance
    if not (guidance and guidance.strip()):
        return
    cleaned = guidance.strip()
    if hasattr(service._engine, "_edit"):
        with service._engine._edit(request.run_id) as edited:
            edited.context["_operatorGuidance"] = cleaned
    else:
        run.context["_operatorGuidance"] = cleaned
    if agent_id is not None:
        deliver_guidance(
            service._engine, request.run_id, guidance=cleaned, operator=request.operator
        )
        service._record_approval_decision(run, agent_id, "REQUEST_CHANGES")


def _call_engine_resume(service: Any, request: EscalationResume) -> Any:
    if request.extra_fixes is not None:
        return service._engine.resume(
            request.run_id,
            reason=request.reason,
            operator=request.operator,
            extra_fixes=request.extra_fixes,
        )
    return service._engine.resume(request.run_id, reason=request.reason, operator=request.operator)


def resume_escalated_run(service: Any, request: EscalationResume) -> dict[str, Any] | None:
    """Grant an escalated run a fresh fix budget and drive it on."""
    run_id = request.run_id
    run = service._operator_target(run_id)
    _require_escalated(service, run, run_id, "resumed with a new fix budget")
    if run.state.stage == ESCALATED_STAGE:
        is_env, _, _ = classify_test_env_failure_details(
            run.artifacts.get("TEST_REPORT"),
            run.artifacts.get("CODE"),
        )
        if is_env:
            raise ValueError("Fix the environment, then use Retest")
    if (
        run.state.stage != TEST_ESCALATED_STAGE
        and _latest_escalation_reason(run) in PREFLIGHT_ENV_REASONS
    ):
        raise ValueError("Fix the environment, then use Retest")
    refresh_test_configuration(service, run)
    agent_id = escalated_agent_id(service, run)
    view = service._operator_call(
        "escalation resume", lambda: _call_engine_resume(service, request)
    )
    _deliver_resume_guidance(service, run, agent_id, request)
    service._drive_in_background(run_id)
    return view


def rewind_escalated_run(service: Any, request: Any) -> dict[str, Any] | None:
    """Rewind an escalated run into a new child run at PLAN or IMPLEMENTING."""
    from asf.orchestrator.operator_actions import rewind_escalated_execution

    def _do_rewind() -> WorkflowExecution:
        child_exec = rewind_escalated_execution(service._engine, request)
        tracked = getattr(service, "_tracked", None)
        if isinstance(tracked, list) and child_exec.id not in tracked:
            tracked.append(child_exec.id)
        return child_exec

    child = service._operator_call("escalation rewind", _do_rewind)
    if isinstance(child, dict) and isinstance(child.get("id"), str):
        service._drive_in_background(child["id"])
        return child
    return None


def _retest_code_fix_env(
    service: Any,
    run: WorkflowExecution,
    *,
    reason: str,
    operator: str,
) -> dict[str, Any] | None:
    is_env, _, _ = classify_test_env_failure_details(
        run.artifacts.get("TEST_REPORT"),
        run.artifacts.get("CODE"),
    )
    if not is_env:
        raise ValueError(f"Run '{run.id}' at {ESCALATED_STAGE} is not an ENV_FAILURE; use Resume")

    def _retest() -> WorkflowExecution:
        with service._engine._edit(run.id) as edited:
            edited.state = apply(service._engine._graph, edited.state, Trigger.ADVANCE)
            service._engine._event(
                edited,
                "WORKFLOW_RESUMED",
                f"Operator '{operator}' triggered retest: {reason}",
                metadata={"operator": operator, "reason": reason},
            )
            return edited

    view: dict[str, Any] | None = service._operator_call("escalation retest", _retest)
    service._drive_in_background(run.id)
    return view


def retest_escalated_run(
    service: Any,
    run_id: str,
    *,
    reason: str = "Retest after environment fix",
    operator: str = "operator",
) -> dict[str, Any] | None:
    """Re-run tests for a TEST_ESCALATED or ENV_FAILURE-escalated run without entering Fix."""
    run = service._operator_target(run_id)
    refresh_test_configuration(service, run)
    if run.state.stage == ESCALATED_STAGE:
        return _retest_code_fix_env(service, run, reason=reason, operator=operator)
    is_preflight_env = (
        service._workflow_status(run) == "ESCALATED"
        and _latest_escalation_reason(run) in PREFLIGHT_ENV_REASONS
    )
    if run.state.stage == TEST_ESCALATED_STAGE or is_preflight_env:
        view: dict[str, Any] | None = service._operator_call(
            "escalation retest",
            lambda: service._engine.resume(run_id, reason=reason, operator=operator),
        )
        service._drive_in_background(run_id)
        return view
    raise ValueError(
        f"Run '{run_id}' is at {run.state.stage}; "
        "only TEST_ESCALATED or ENV_FAILURE runs can retest"
    )


def approve_escalated_run(
    service: Any, run_id: str, *, reason: str, operator: str = "operator"
) -> dict[str, Any] | None:
    """Approve an escalated gate's artifact anyway and drive on.

    The decision is recorded on a fresh approval request as
    the service reviewer (kind HUMAN); the reason is its
    comment. Only an escalated approval gate qualifies.
    """
    run = service._operator_target(run_id)
    _require_escalated(service, run, run_id, "approved anyway")
    step = service._step_for_stage(run, run.state.stage)
    if step is None or not step.requires_approval:
        raise ValueError(
            f"Run '{run_id}' escalated at {run.state.stage}, which is not "
            "an approval gate; approve-anyway does not apply"
        )
    agent_id = escalated_agent_id(service, run)

    def _approve_and_audit() -> WorkflowExecution:
        approved = approve_anyway(
            service._engine, run_id, reviewer=service._reviewer, comment=reason
        )
        from asf.orchestrator.operator_actions import OperatorAction, record_operator_action

        with service._engine._edit(run_id) as edited:
            record_operator_action(
                service._engine,
                edited,
                OperatorAction(action="approve", operator=operator, reason=reason),
            )
        return approved

    view = service._operator_call("escalation approve", _approve_and_audit)
    service._record_approval_decision(run, agent_id, "APPROVED")
    service._drive_in_background(run_id)
    return view


def _try_retrigger_provider(service: Any, run: WorkflowExecution) -> None:
    from asf.integrations.hosting.ci_logs import retrigger_provider_pipeline

    resolver = getattr(service._engine, "_integration_resolver", None)
    if not callable(resolver):
        return
    ctx = resolver(run)
    if ctx is not None and getattr(ctx, "provider", None) is not None:
        retrigger_provider_pipeline(
            ctx.provider,
            branch=run.branch_name or "",
            commit_sha=run.last_pushed_commit_sha or "",
        )


def retrigger_ci_escalation(
    service: Any,
    run_id: str,
    *,
    reason: str = "Retrigger CI pipeline",
    operator: str = "operator",
) -> dict[str, Any] | None:
    """Retrigger CI pipeline for a CI_ESCALATED run and resume waiting."""
    run = service._operator_target(run_id)
    if run.state.stage != CI_ESCALATED_STAGE:
        raise ValueError(f"Run '{run_id}' is at {run.state.stage}; only CI_ESCALATED can retrigger")
    _try_retrigger_provider(service, run)

    def _retrigger() -> WorkflowExecution:
        with service._engine._edit(run.id) as edited:
            edited.state = apply(service._engine._graph, edited.state, Trigger.RETRIGGER)
            service._engine._event(
                edited,
                "CI_RETRIGGERED",
                f"Operator '{operator}' retriggered CI: {redact_text(reason)}",
                metadata={"operator": operator, "reason": redact_text(reason)},
            )
            return edited

    view: dict[str, Any] | None = service._operator_call("ci retrigger", _retrigger)
    service._drive_in_background(run.id)
    return view


def send_ci_to_fix(
    service: Any,
    run_id: str,
    *,
    reason: str = "Send CI failure to Fix agent",
    operator: str = "operator",
) -> dict[str, Any] | None:
    """Route a CI_ESCALATED run into CODE_FIX with its CI_REPORT."""
    from asf.state_machine.machine import InvalidTransition

    run = service._operator_target(run_id)
    if run.state.stage != CI_ESCALATED_STAGE:
        raise ValueError(
            f"Run '{run_id}' is at {run.state.stage}; only CI_ESCALATED can send to fix"
        )

    def _send_to_fix() -> WorkflowExecution:
        with service._engine._edit(run.id) as edited:
            try:
                edited.state = apply(service._engine._graph, edited.state, Trigger.CI_FIX)
            except InvalidTransition as exc:
                raise ValueError(str(exc)) from None
            service._engine._event(
                edited,
                "CI_FIX_REQUESTED",
                f"Operator '{operator}' sent CI failure to Fix: {redact_text(reason)}",
                metadata={"operator": operator, "reason": redact_text(reason)},
            )
            return edited

    view: dict[str, Any] | None = service._operator_call("ci send to fix", _send_to_fix)
    service._drive_in_background(run.id)
    return view
