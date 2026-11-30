"""CI gate evaluation, SHA-reuse check, and 120s grace period."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from asf.agents._shared.security import redact_text
from asf.contracts.models import AgentRequest, AgentResult, PlatformError, RunMetrics
from asf.integrations.hosting.ports import HostingError, HostingProvider, PipelineRef

_HEX_40 = re.compile(r"^[0-9a-f]{40}$")
_CI_GRACE_SECONDS = 120.0


@dataclass(frozen=True)
class _FailureSpec:
    code: str
    message: str
    retryable: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    output: dict[str, Any] | None = None


def _metrics(request: AgentRequest, started: datetime, now: datetime) -> RunMetrics:
    attempt = request.metadata.get("attempt")
    return RunMetrics(
        duration_seconds=max(0.0, (now - started).total_seconds()),
        revision_count=0,
        attempt=attempt if isinstance(attempt, int) and attempt >= 1 else 1,
    )


def _fail_result(
    request: AgentRequest,
    started: datetime,
    now: datetime,
    spec: _FailureSpec,
) -> AgentResult:
    return AgentResult(
        request_id=request.request_id,
        agent_id=request.agent_id,
        status="FAILED",
        output=spec.output,
        metrics=_metrics(request, started, now),
        errors=[
            PlatformError(
                code=spec.code,
                message=redact_text(spec.message),
                category="INTEGRATION",
                details=spec.details,
                retryable=spec.retryable,
                timestamp=now,
            )
        ],
    )


def _success_result(
    request: AgentRequest,
    started: datetime,
    now: datetime,
    output: dict[str, Any],
) -> AgentResult:
    return AgentResult(
        request_id=request.request_id,
        agent_id=request.agent_id,
        status="SUCCESS",
        output=output,
        metrics=_metrics(request, started, now),
    )


def _grace_elapsed(request: AgentRequest, now: datetime) -> float:
    raw = request.metadata.get("pushedAt")
    if not isinstance(raw, str) or not raw:
        return 0.0
    try:
        pushed_at = datetime.fromisoformat(raw)
    except ValueError:
        return 0.0
    return max(0.0, (now - pushed_at).total_seconds())


def _evaluate_missing_pipeline(
    request: AgentRequest,
    now: datetime,
    output: dict[str, Any],
) -> AgentResult:
    if _grace_elapsed(request, now) < _CI_GRACE_SECONDS:
        spec = _FailureSpec(
            code="PIPELINE_PENDING_CREATION",
            message="CI pipeline has not been created yet; waiting within 120s grace period",
            retryable=True,
            output=output,
        )
        return _fail_result(request, now, now, spec)
    output["ciStatus"] = "no CI configured"
    return _success_result(request, now, now, output)


def _failure_for_pipeline(
    pipeline: PipelineRef,
    output: dict[str, Any],
) -> _FailureSpec | None:
    if pipeline.status == "RUNNING":
        return _FailureSpec(
            code="PIPELINE_RUNNING",
            message=f"CI pipeline {pipeline.id} is still running",
            retryable=True,
            output=output,
        )
    if pipeline.status == "FAIL":
        return _FailureSpec(
            code="PIPELINE_FAILED",
            message=f"CI pipeline {pipeline.id} failed",
            output=output,
        )
    if pipeline.status == "UNKNOWN":
        details = {"pipelineId": pipeline.id, "pipelineUrl": redact_text(pipeline.url)}
        return _FailureSpec(
            code="PIPELINE_UNKNOWN",
            message=f"CI pipeline {pipeline.id} ended with unknown status (cancelled or skipped)",
            details=details,
            output=output,
        )
    return None


def evaluate_pipeline_gate(
    request: AgentRequest,
    now: datetime,
    output: dict[str, Any],
    pipeline: PipelineRef | None,
) -> AgentResult:
    """Evaluate provider pipeline status (including 120s grace and PIPELINE_UNKNOWN)."""
    if pipeline is None:
        return _evaluate_missing_pipeline(request, now, output)
    failure = _failure_for_pipeline(pipeline, output)
    if failure is not None:
        return _fail_result(request, now, now, failure)
    return _success_result(request, now, now, output)


def _check_base_divergence(
    provider: HostingProvider,
    request: AgentRequest,
    base_branch: str,
    now: datetime,
) -> tuple[str | None, AgentResult | None]:
    base_head = provider.remote_branch_head(branch=base_branch)
    recorded_base = request.metadata.get("baseCommitSha")
    if isinstance(recorded_base, str) and recorded_base and base_head != recorded_base:
        spec = _FailureSpec(
            code="VALIDATION_FAILED",
            message=f"Remote base branch {base_branch} diverged while run was in progress",
            details={"expectedBaseSha": recorded_base, "actualBaseSha": base_head},
        )
        return None, _fail_result(request, now, now, spec)
    return base_head, None


def _push_new_commit(
    provider: HostingProvider,
    request: AgentRequest,
    push_args: Mapping[str, Any],
    now: datetime,
) -> str | AgentResult:
    push = provider.push_changeset(
        branch=str(push_args["branch"]),
        base_branch=str(push_args["base_branch"]),
        changes=push_args["changes"],
        message=str(push_args["message"]),
    )
    if _HEX_40.fullmatch(push.commit_sha):
        return push.commit_sha
    spec = _FailureSpec("VALIDATION_FAILED", "Hosting provider returned an invalid commit SHA")
    return _fail_result(request, now, now, spec)


def _resolve_commit_sha(
    provider: HostingProvider,
    request: AgentRequest,
    push_args: Mapping[str, Any],
    now: datetime,
) -> str | AgentResult:
    branch = str(push_args["branch"])
    recorded = request.metadata.get("lastPushedCommitSha")
    head = provider.remote_branch_head(branch=branch)
    if isinstance(recorded, str) and recorded:
        if head != recorded:
            spec = _FailureSpec(
                code="VALIDATION_FAILED",
                message=f"Remote branch {branch} head does not match recorded pushed commit",
                details={"expectedSha": recorded, "actualSha": head},
            )
            return _fail_result(request, now, now, spec)
        return recorded
    raw_pushed = request.metadata.get("pushedCommits")
    pushed_set = set(raw_pushed) if isinstance(raw_pushed, list) else set()
    if head is not None and head not in pushed_set:
        spec = _FailureSpec(
            code="VALIDATION_FAILED",
            message=f"Remote branch {branch} already exists from an unrelated source",
            details={"remoteHead": head},
        )
        return _fail_result(request, now, now, spec)
    return _push_new_commit(provider, request, push_args, now)


def _hosting_error_result(
    request: AgentRequest,
    started: datetime,
    now: datetime,
    error_and_output: tuple[HostingError, dict[str, Any]],
) -> AgentResult:
    error, output = error_and_output
    spec = _FailureSpec(
        code="HOSTING_ERROR",
        message=str(error),
        retryable=error.retryable,
        details={"httpStatus": error.status} if error.status else {},
        output=output if "commit" in output else None,
    )
    return _fail_result(request, started, now, spec)


def _open_cr(
    provider: HostingProvider, push_args: Mapping[str, Any], output: dict[str, Any]
) -> None:
    cr = provider.open_change_request(
        branch=str(push_args["branch"]),
        base_branch=str(push_args["base_branch"]),
        title=str(push_args["title"]),
        description=str(push_args["description"]),
    )
    output["changeRequest"] = {"id": cr.id, "url": cr.url, "state": cr.state}


def _run_provider_cycle(
    provider: HostingProvider,
    request: AgentRequest,
    push_args: Mapping[str, Any],
    clock: Callable[[], datetime],
) -> tuple[PipelineRef | None, dict[str, Any]] | AgentResult:
    started = clock()
    branch = str(push_args["branch"])
    output: dict[str, Any] = {"hosting": "configured", "branch": branch}
    try:
        base_head, base_err = _check_base_divergence(
            provider, request, str(push_args["base_branch"]), started
        )
        if base_err is not None:
            return base_err
        if isinstance(base_head, str) and _HEX_40.fullmatch(base_head):
            output["baseCommitSha"] = base_head
        sha_or_fail = _resolve_commit_sha(provider, request, push_args, started)
        if isinstance(sha_or_fail, AgentResult):
            return sha_or_fail
        output["commit"] = sha_or_fail
        _open_cr(provider, push_args, output)
        return provider.pipeline_status(branch=branch, commit_sha=sha_or_fail), output
    except HostingError as error:
        return _hosting_error_result(request, started, clock(), (error, output))


def execute_run_pipeline(
    provider: HostingProvider,
    request: AgentRequest,
    push_args: Mapping[str, Any],
    clock: Callable[[], datetime],
) -> AgentResult:
    """Push (unless already pushed for this run), open CR, and check SHA-matched CI."""
    outcome = _run_provider_cycle(provider, request, push_args, clock)
    if isinstance(outcome, AgentResult):
        return outcome
    pipeline, output = outcome
    url = redact_text(pipeline.url) if pipeline is not None else ""
    output["pipeline"] = (
        {"id": pipeline.id, "status": pipeline.status, "url": url} if pipeline else None
    )
    return evaluate_pipeline_gate(request, clock(), output, pipeline)
