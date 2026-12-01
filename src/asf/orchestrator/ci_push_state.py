"""Track pushed CI commit SHA and timestamp on WorkflowExecution."""

from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from asf.agents._shared.security import redact_text
from asf.contracts.models import AgentResult
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import StageKind, Trigger, kind_of
from asf.state_machine.machine import InvalidTransition
from asf.workflow.definition import WorkflowStepDef

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator

_CI_ACTION = "run-pipeline"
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
    if kind in (StageKind.COMPLETED, StageKind.FAILED, StageKind.CANCELLED):
        if run.finished_at is None:
            run.finished_at = now
    else:
        run.finished_at = None


def run_traceability_fields(run: WorkflowExecution) -> dict[str, Any]:
    """Return branch/commit/CR/excludedFiles fields for workflow API views."""
    cr_url = run.change_request.get("url") if isinstance(run.change_request, dict) else None
    return {
        "branchName": run.branch_name,
        "lastPushedCommitSha": run.last_pushed_commit_sha,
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
        if kind in (StageKind.COMPLETED, StageKind.FAILED, StageKind.CANCELLED):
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
