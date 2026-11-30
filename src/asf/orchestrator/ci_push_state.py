"""Track pushed CI commit SHA and timestamp on WorkflowExecution."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from asf.contracts.models import AgentResult
from asf.orchestrator.execution import WorkflowExecution
from asf.workflow.definition import WorkflowStepDef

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
