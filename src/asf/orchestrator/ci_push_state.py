"""Track pushed CI commit SHA and timestamp on WorkflowExecution."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from asf.agents._shared.security import redact_text
from asf.common.constants.errors import (
    ERR_CI_FAILED,
    ERR_CI_GATE_MISSING,
    ERR_INTEGRATION_UNAVAILABLE,
)
from asf.common.constants.limits import DEFAULT_CI_TIMEOUT_SECONDS
from asf.common.constants.workflow import (
    DELIVERY_MODE_DIRECT_PUSH,
    DELIVERY_MODE_PULL_REQUEST,
)
from asf.contracts.models import AgentResult
from asf.integrations.hosting.ci_gate import CommitGateRequest, evaluate_commit_ci_gate
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.state_transitions import OverrideTransition, apply_override
from asf.state_machine import RunState, StageKind, Trigger, kind_of
from asf.state_machine.machine import InvalidTransition
from asf.tools.branch_integration import (
    BranchIntegrationError,
    MergePushRequest,
    merge_and_push_target,
    push_working_branch,
    sync_working_branch_with_target,
)
from asf.tools.direct_push import DirectPushRequest, direct_commit_and_push
from asf.tools.worktree import run_git
from asf.workflow.definition import WorkflowStepDef

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator

_CI_ACTION = "run-pipeline"
_MERGE_ACTION = "await-merge"
_HEX_40 = re.compile(r"^[0-9a-f]{40}$")


def _ordered_item_changes(run: WorkflowExecution) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item_id in run.task_order:
        code = (run.item_results.get(item_id) or {}).get("CODE")
        if code is None or not isinstance(code.content, dict):
            continue
        seen_ids.add(code.id)
        items.append({"taskItemId": item_id, "changeSet": code.content.get("changeSet")})
    fallback = run.artifacts.get("CODE")
    if (
        fallback is not None
        and isinstance(fallback.content, dict)
        and (not items or fallback.id not in seen_ids)
    ):
        items.append({"taskItemId": run.task_id, "changeSet": fallback.content.get("changeSet")})
    return items


def ci_push_metadata(run: WorkflowExecution, step: WorkflowStepDef, attempt: int) -> dict[str, Any]:
    """Return request metadata including branchName, SHA, and pushedAt for CI."""
    meta: dict[str, Any] = {"attempt": attempt, "runId": run.id, "stepId": step.id}
    if step.action == _MERGE_ACTION:
        if run.branch_name is not None:
            meta["branchName"] = run.branch_name
        return meta
    if step.action != _CI_ACTION:
        return meta
    if run.branch_name is not None:
        meta["branchName"] = run.branch_name
    if run.base_commit_sha is not None:
        meta["baseCommitSha"] = run.base_commit_sha
    if run.pushed_commits:
        meta["pushedCommits"] = list(run.pushed_commits)
    if run.last_pushed_commit_sha is not None:
        meta["lastPushedCommitSha"] = run.last_pushed_commit_sha
    if run.pushed_at is not None:
        meta["pushedAt"] = run.pushed_at.isoformat()
    item_changes = _ordered_item_changes(run)
    if item_changes:
        meta["itemChanges"] = item_changes
    return meta


def _record_base_and_cr(run: WorkflowExecution, output: dict[str, Any]) -> None:
    base_sha = output.get("baseCommitSha")
    if isinstance(base_sha, str) and _HEX_40.fullmatch(base_sha) and run.base_commit_sha is None:
        run.base_commit_sha = base_sha
    cr = output.get("changeRequest")
    if isinstance(cr, dict):
        run.change_request = dict(cr)


def record_pushed_commit(
    run: WorkflowExecution,
    step: WorkflowStepDef,
    result: AgentResult,
    now: datetime,
) -> None:
    """Record valid 40-hex commit SHA and CR metadata from run-pipeline output."""
    if step.action != _CI_ACTION or not isinstance(result.output, dict):
        return
    _record_base_and_cr(run, result.output)
    commit = result.output.get("commit")
    if not isinstance(commit, str) or not _HEX_40.fullmatch(commit):
        return
    if commit not in run.pushed_commits:
        run.pushed_commits.append(commit)
    if commit != run.last_pushed_commit_sha:
        run.last_pushed_commit_sha = commit
        run.pushed_at = now


def stamp_finished_at(graph: Any, run: WorkflowExecution, now: datetime) -> None:
    """Record finished_at on terminal stages and clear it on non-terminal stages."""
    kind = kind_of(graph, run.state.stage)
    if kind in (
        StageKind.COMPLETED,
        StageKind.COMPLETED_WITH_WARNINGS,
        StageKind.FAILED,
        StageKind.CANCELLED,
        StageKind.BLOCKED,
    ):
        if run.finished_at is None:
            run.finished_at = now
    else:
        run.finished_at = None


def run_traceability_fields(run: WorkflowExecution) -> dict[str, Any]:
    """Return branch/commit/CR/excludedFiles fields for workflow API views."""
    cr_url = run.change_request.get("url") if isinstance(run.change_request, dict) else None
    return {
        "branchName": run.branch_name,
        "targetBranch": run.target_branch,
        "lastPushedCommitSha": run.last_pushed_commit_sha,
        "ciVerifiedCommitSha": run.ci_verified_commit_sha,
        "integrationSteps": dict(run.integration_steps),
        "teamsReportStatus": run.teams_report_status,
        "changeRequestUrl": cr_url if isinstance(cr_url, str) else None,
        "excludedFiles": list(run.excluded_files),
    }


def fail_preflight(
    engine: Orchestrator,
    run_id: str,
    *,
    code: str,
    message: str,
) -> WorkflowExecution:
    """Fail a newly created or resumed run during pre-flight before dispatch."""
    if run_id in engine._active:
        raise ValueError("A running dispatch cannot be failed in pre-flight")
    with engine._edit(run_id) as run:
        kind = kind_of(engine._graph, run.state.stage)
        if kind in (
            StageKind.COMPLETED,
            StageKind.COMPLETED_WITH_WARNINGS,
            StageKind.FAILED,
            StageKind.CANCELLED,
            StageKind.BLOCKED,
        ):
            raise InvalidTransition(run.state.stage, Trigger.FAIL.value)
        if run.in_flight is not None:
            raise ValueError("Run already has an in-flight dispatch")
        engine._fail(run, code, redact_text(message), "INTEGRATION")
    return engine.get(run_id)


def run_preflight_for_run(service: Any, run_id: str, project_id: str) -> bool:
    """Execute project pre-flight check; fail the run cleanly on PreflightError."""
    from asf.integrations.hosting.provider_source import PreflightError, build_preflight

    preflight = getattr(service, "_preflight_override", None)
    if preflight is None:
        tokens = service._hosting_tokens.get if service._hosting_tokens is not None else None
        preflight = build_preflight(
            profiles=lambda pid: service._project_profiles.get(pid),
            tokens=tokens,
        )
    try:
        preflight(project_id)
    except PreflightError as error:
        fail_preflight(service._engine, run_id, code=error.code, message=error.message)
        return False
    return True


@dataclass(frozen=True)
class IntegrationContext:
    """Project Git/CI/Teams integration settings resolved for one run."""

    repo_path: Path
    worktree_path: Path
    provider: Any = None
    required_checks: tuple[str, ...] = ()
    ci_timeout_seconds: int = DEFAULT_CI_TIMEOUT_SECONDS
    poll_interval_seconds: float = 5.0
    retest_fn: Callable[[WorkflowExecution], bool] | None = None


def _evaluate_ci_gate(
    engine: Orchestrator,
    run: WorkflowExecution,
    ctx: IntegrationContext,
    sha: str,
) -> str | None:
    if ctx.provider is None or not run.branch_name:
        run.integration_steps["ciGate"] = "FAILED"
        engine._fail(run, ERR_CI_GATE_MISSING, "CI provider is not configured", "INTEGRATION")
        return None
    gate = evaluate_commit_ci_gate(
        ctx.provider,
        CommitGateRequest(
            branch=run.branch_name,
            commit_sha=sha,
            required_checks=ctx.required_checks,
            timeout_seconds=ctx.ci_timeout_seconds,
            poll_interval_seconds=ctx.poll_interval_seconds,
        ),
    )
    if gate.status != "PASS":
        run.integration_steps["ciGate"] = "FAILED"
        from asf.orchestrator.ci_feedback import handle_ci_gate_failure

        handle_ci_gate_failure(engine, run, ctx, gate)
        return None
    run.ci_verified_commit_sha = gate.commit_sha
    run.integration_steps["ciGate"] = "PASSED"
    return gate.commit_sha


def _push_and_verify_ci(
    engine: Orchestrator,
    run: WorkflowExecution,
    ctx: IntegrationContext,
) -> str | None:
    if not run.branch_name:
        engine._fail(run, ERR_CI_FAILED, "Working branch is missing", "INTEGRATION")
        return None
    try:
        sha = push_working_branch(ctx.worktree_path, run.branch_name)
    except BranchIntegrationError as err:
        run.integration_steps["pushWorkingBranch"] = "FAILED"
        engine._fail(run, err.code, err.message, "INTEGRATION")
        return None
    run.pushed_commit_sha = sha
    run.last_pushed_commit_sha = sha
    run.pushed_at = engine._now()
    run.integration_steps["pushWorkingBranch"] = "PASSED"
    return _evaluate_ci_gate(engine, run, ctx, sha)


def _handle_target_drift(
    engine: Orchestrator,
    run: WorkflowExecution,
    ctx: IntegrationContext,
) -> str | None:
    if not run.branch_name or not run.target_branch:
        return None
    try:
        drifted = sync_working_branch_with_target(
            ctx.repo_path, ctx.worktree_path, run.branch_name, run.target_branch
        )
    except BranchIntegrationError as err:
        run.integration_steps["mergeTarget"] = "FAILED"
        engine._fail(run, err.code, err.message, "INTEGRATION")
        return None
    if not drifted:
        return run.ci_verified_commit_sha
    if ctx.retest_fn is None or not ctx.retest_fn(run):
        run.integration_steps["localTests"] = "FAILED"
        msg = (
            "Local test runner unavailable after target branch drift"
            if ctx.retest_fn is None
            else "Local tests failed after target branch sync"
        )
        engine._fail(run, ERR_CI_FAILED, msg, "INTEGRATION")
        return None
    run.integration_steps["localTests"] = "PASSED"
    return _push_and_verify_ci(engine, run, ctx)


def _target_head_sha(ctx: IntegrationContext, target_branch: str | None) -> str | None:
    if not target_branch:
        return None
    return run_git(ctx.repo_path, "rev-parse", f"refs/heads/{target_branch}").strip()


def _record_merge_error(
    engine: Orchestrator,
    run: WorkflowExecution,
    err: BranchIntegrationError,
) -> None:
    if err.local_merged:
        run.integration_steps["mergeTarget"] = "PASSED"
        run.integration_steps["pushTarget"] = "FAILED"
        run.pushed_commit_sha = err.pushed_commit_sha
    else:
        run.integration_steps["mergeTarget"] = "FAILED"
    engine._fail(run, err.code, err.message, "INTEGRATION")


def _apply_merge_and_push(
    engine: Orchestrator,
    run: WorkflowExecution,
    ctx: IntegrationContext,
    verified_sha: str,
) -> bool:
    if not run.branch_name or not run.target_branch:
        return True
    expected_target = _target_head_sha(ctx, run.target_branch)
    req = MergePushRequest(
        repo_path=ctx.repo_path,
        worktree_path=ctx.worktree_path,
        working_branch=run.branch_name,
        target_branch=run.target_branch,
        verified_commit_sha=verified_sha,
        expected_target_sha=expected_target,
        require_target_checked_out=True,
    )
    try:
        merge_sha = merge_and_push_target(req)
    except BranchIntegrationError as err:
        _record_merge_error(engine, run, err)
        return False
    run.integration_steps["mergeTarget"] = "PASSED"
    run.integration_steps["pushTarget"] = "PASSED"
    run.pushed_commit_sha = merge_sha
    return True


def run_post_test_integration(
    engine: Orchestrator,
    run: WorkflowExecution,
    ctx: IntegrationContext,
) -> bool:
    """Run strict push -> CI gate -> drift sync -> merge -> push target after tests pass."""
    run.integration_steps["localTests"] = "PASSED"
    verified_sha = _push_and_verify_ci(engine, run, ctx)
    if verified_sha is None:
        return False
    verified_sha = _handle_target_drift(engine, run, ctx)
    if verified_sha is None:
        return False
    return _apply_merge_and_push(engine, run, ctx, verified_sha)


def _resolve_integration_context(
    engine: Orchestrator,
    run: WorkflowExecution,
) -> IntegrationContext | None:
    resolver = engine._integration_resolver
    if resolver is None:
        engine._fail(
            run,
            ERR_INTEGRATION_UNAVAILABLE,
            "Git/CI integration resolver is not configured",
            "INTEGRATION",
        )
        return None
    try:
        ctx = resolver(run)
    except Exception as exc:
        engine._fail(run, ERR_INTEGRATION_UNAVAILABLE, redact_text(str(exc)), "INTEGRATION")
        return None
    if ctx is None:
        engine._fail(
            run,
            ERR_INTEGRATION_UNAVAILABLE,
            "Git/CI integration context is unavailable for targetBranch run",
            "INTEGRATION",
        )
    return ctx


def _changed_paths_for_run(run: WorkflowExecution) -> tuple[str, ...]:
    paths: list[str] = []
    for entry in _ordered_item_changes(run):
        raw_cs = entry.get("changeSet")
        changes = raw_cs.get("changes") if isinstance(raw_cs, dict) else None
        if not isinstance(changes, list):
            continue
        for change in changes:
            path = change.get("path") if isinstance(change, dict) else None
            if isinstance(path, str) and path.strip():
                paths.append(path.strip())
    return tuple(dict.fromkeys(paths))


def _direct_commit_message(run: WorkflowExecution) -> str:
    raw_title = run.context.get("title") if isinstance(run.context, dict) else None
    title = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else run.task_id
    prefix = "fix" if run.context.get("workflowType") == "bug-fix" else "feat"
    return f"{prefix}({run.task_id}): {title}"[:72]


def _record_direct_push_error(
    engine: Orchestrator,
    run: WorkflowExecution,
    err: BranchIntegrationError,
) -> None:
    if err.local_merged:
        run.integration_steps["directCommit"] = "PASSED"
        run.integration_steps["directPush"] = "FAILED"
        run.pushed_commit_sha = err.pushed_commit_sha
    else:
        run.integration_steps["directCommit"] = "FAILED"
    engine._fail(run, err.code, err.message, "INTEGRATION")


def _run_direct_push_integration(
    engine: Orchestrator,
    run: WorkflowExecution,
    ctx: IntegrationContext,
) -> bool:
    run.integration_steps["localTests"] = "PASSED"
    if not run.target_branch:
        engine._fail(run, ERR_CI_FAILED, "targetBranch is required for direct-push", "INTEGRATION")
        return False
    req = DirectPushRequest(
        repo_path=ctx.repo_path,
        target_branch=run.target_branch,
        changed_paths=_changed_paths_for_run(run),
        commit_message=_direct_commit_message(run),
    )
    try:
        result = direct_commit_and_push(req)
    except BranchIntegrationError as err:
        _record_direct_push_error(engine, run, err)
        return False
    run.integration_steps["directCommit"] = "PASSED"
    run.integration_steps["directPush"] = "PASSED"
    run.pushed_commit_sha = result.commit_sha
    run.last_pushed_commit_sha = result.commit_sha
    run.pushed_at = engine._now()
    return True


def maybe_run_post_test_integration(
    engine: Orchestrator,
    run: WorkflowExecution,
    next_state: RunState,
    *,
    skipped: bool,
) -> bool:
    """Fail-closed gate before COMPLETED when ``run.target_branch`` is set."""
    if skipped or kind_of(engine._graph, next_state.stage) != StageKind.COMPLETED:
        return True
    delivery_mode = run.context.get("deliveryMode") if isinstance(run.context, dict) else None
    if delivery_mode == DELIVERY_MODE_PULL_REQUEST:
        return True
    if run.target_branch is None:
        return True
    ctx = _resolve_integration_context(engine, run)
    if ctx is None:
        return False
    if delivery_mode == DELIVERY_MODE_DIRECT_PUSH:
        return _run_direct_push_integration(engine, run, ctx)
    return run_post_test_integration(engine, run, ctx)


def _should_downgrade_to_warnings(
    run: WorkflowExecution,
    kind: StageKind,
    *,
    sent: bool,
) -> bool:
    if sent or kind != StageKind.COMPLETED:
        return False
    if run.target_branch is None:
        return True
    return (
        run.integration_steps.get("mergeTarget") == "PASSED"
        and run.integration_steps.get("pushTarget") == "PASSED"
    )


def send_terminal_teams_report(
    engine: Orchestrator,
    run: WorkflowExecution,
    reporter: Callable[[WorkflowExecution], bool | None] | None,
) -> None:
    """Send terminal Teams report; downgrade COMPLETED -> COMPLETED_WITH_WARNINGS on failure."""
    if reporter is None:
        return
    kind = kind_of(engine._graph, run.state.stage)
    if kind not in (StageKind.COMPLETED, StageKind.FAILED, StageKind.CANCELLED, StageKind.BLOCKED):
        return
    try:
        outcome = reporter(run)
    except Exception:
        outcome = False
    if outcome is None:
        return
    sent = bool(outcome)
    run.teams_report_status = "SENT" if sent else "FAILED"
    run.integration_steps["teamsReport"] = run.teams_report_status
    if _should_downgrade_to_warnings(run, kind, sent=sent):
        apply_override(
            engine._graph,
            run,
            OverrideTransition.COMPLETED_DOWNGRADE_TO_WARNINGS,
        )
