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


def ci_push_metadata(run: WorkflowExecution, step: WorkflowStepDef, attempt: int) -> dict[str, Any]:
    """Return request metadata including lastPushedCommitSha and pushedAt for CI."""
    meta: dict[str, Any] = {"attempt": attempt, "runId": run.id, "stepId": step.id}
    if step.action != _CI_ACTION:
        return meta
    if run.last_pushed_commit_sha is not None:
        meta["lastPushedCommitSha"] = run.last_pushed_commit_sha
    if run.pushed_at is not None:
        meta["pushedAt"] = run.pushed_at.isoformat()
    return meta


def record_pushed_commit(
    run: WorkflowExecution,
    step: WorkflowStepDef,
    result: AgentResult,
    now: datetime,
) -> None:
    """Record valid 40-hex commit SHA from run-pipeline output on SUCCESS or FAILED."""
    if step.action != _CI_ACTION or not isinstance(result.output, dict):
        return
    commit = result.output.get("commit")
    if not isinstance(commit, str) or not _HEX_40.fullmatch(commit):
        return
    if commit != run.last_pushed_commit_sha:
        run.last_pushed_commit_sha = commit
        run.pushed_at = now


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
