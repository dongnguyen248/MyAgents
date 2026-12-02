"""CI gate evaluation, SHA-reuse check, and 120s grace period."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from asf.agents._shared.security import redact_text
from asf.common.constants.errors import (
    ERR_CI_FAILED,
    ERR_CI_GATE_MISSING,
    ERR_CI_TIMEOUT,
    ERR_INTEGRATION_UNAVAILABLE,
)
from asf.common.constants.limits import DEFAULT_CI_TIMEOUT_SECONDS
from asf.contracts.models import AgentRequest, AgentResult, PlatformError, RunMetrics
from asf.integrations.hosting.ports import (
    CommitCheck,
    HostingError,
    HostingProvider,
    PipelineRef,
)
from asf.integrations.hosting.pre_push_check import (
    validate_changesets_for_push,
    validate_worktree_for_push,
)
from asf.tools.changeset import ChangeSet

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
    if request.context.get("targetBranch"):
        spec = _FailureSpec(
            code=ERR_CI_GATE_MISSING,
            message="No CI pipeline or check reported after grace period",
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


def _sequential_changesets(
    request: AgentRequest, default_changes: ChangeSet
) -> list[tuple[str, ChangeSet]]:
    raw_items = request.metadata.get("itemChanges")
    if isinstance(raw_items, list) and raw_items:
        pairs: list[tuple[str, ChangeSet]] = []
        for idx, item in enumerate(raw_items, start=1):
            if not isinstance(item, Mapping):
                continue
            raw_cs = item.get("changeSet")
            if not isinstance(raw_cs, Mapping) or not raw_cs.get("changes"):
                continue
            cs = ChangeSet.model_validate(raw_cs)
            pairs.append((str(item.get("taskItemId") or f"item-{idx}"), cs))
        return pairs
    return [(request.task_id, default_changes)] if default_changes.changes else []


def _push_worktree(
    provider: HostingProvider,
    request: AgentRequest,
    push_args: Mapping[str, Any],
    now: datetime,
) -> str | AgentResult:
    push = provider.push_branch(
        worktree=Path(str(request.metadata["worktreePath"])),
        branch=str(push_args["branch"]),
        base_branch=str(push_args["base_branch"]),
    )
    if _HEX_40.fullmatch(push.commit_sha):
        return push.commit_sha
    spec = _FailureSpec("VALIDATION_FAILED", "Hosting provider returned an invalid commit SHA")
    return _fail_result(request, now, now, spec)


def _push_new_commit(
    provider: HostingProvider,
    request: AgentRequest,
    push_args: Mapping[str, Any],
    now: datetime,
) -> str | AgentResult:
    wt_raw = request.metadata.get("worktreePath")
    if isinstance(wt_raw, str) and wt_raw:
        return _push_worktree(provider, request, push_args, now)
    branch = str(push_args["branch"])
    pairs = _sequential_changesets(request, push_args["changes"])
    if not pairs:
        return _success_result(
            request,
            now,
            now,
            {"hosting": "configured", "branch": branch, "skipped": True, "reason": "no changes"},
        )
    last_sha = ""
    for item_id, cs in pairs:
        msg = f"{push_args['message']} [{item_id}]" if len(pairs) > 1 else str(push_args["message"])
        push = provider.push_changeset(
            branch=branch, base_branch=str(push_args["base_branch"]), changes=cs, message=msg
        )
        last_sha = push.commit_sha
    if _HEX_40.fullmatch(last_sha):
        return last_sha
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


def _run_pre_push_checks(
    request: AgentRequest, push_args: Mapping[str, Any], now: datetime
) -> AgentResult | None:
    wt_raw = request.metadata.get("worktreePath")
    if isinstance(wt_raw, str) and wt_raw:
        errors = validate_worktree_for_push(Path(wt_raw), str(push_args["base_branch"]))
    else:
        pairs = _sequential_changesets(request, push_args["changes"])
        errors = validate_changesets_for_push([cs for _, cs in pairs])
    if not errors:
        return None
    spec = _FailureSpec(
        code="VALIDATION_FAILED",
        message="Pre-push validation failed: " + "; ".join(errors),
        details={"prePushErrors": errors},
    )
    return _fail_result(request, now, now, spec)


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
        pre_err = _run_pre_push_checks(request, push_args, started)
        if pre_err is not None:
            return pre_err
        sha_or_fail = _resolve_commit_sha(provider, request, push_args, started)
        if isinstance(sha_or_fail, AgentResult):
            return sha_or_fail
        output["commit"] = sha_or_fail
        if not request.context.get("targetBranch"):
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


@dataclass(frozen=True)
class CommitGateRequest:
    branch: str
    commit_sha: str
    required_checks: tuple[str, ...] = ()
    timeout_seconds: int = DEFAULT_CI_TIMEOUT_SECONDS
    poll_interval_seconds: float = 5.0


@dataclass(frozen=True)
class CommitGateResult:
    status: str  # "PASS" | "FAILED"
    commit_sha: str
    code: str | None = None
    message: str = ""
    checks: tuple[CommitCheck, ...] = ()


def _fetch_checks(provider: Any, branch: str, commit_sha: str) -> tuple[CommitCheck, ...]:
    if hasattr(provider, "commit_checks"):
        return tuple(provider.commit_checks(branch=branch, commit_sha=commit_sha))
    pipeline = provider.pipeline_status(branch=branch, commit_sha=commit_sha)
    if pipeline is None:
        return ()
    return (CommitCheck(name="pipeline", status=pipeline.status, url=pipeline.url),)


def _has_missing_or_pending(
    relevant: tuple[CommitCheck, ...],
    by_name: dict[str, CommitCheck],
    required: tuple[str, ...],
) -> bool:
    if not relevant:
        return True
    if required and any(name not in by_name for name in required):
        return True
    return any(check.status in {"RUNNING", "UNKNOWN"} for check in relevant)


def _evaluate_checks_once(
    checks: tuple[CommitCheck, ...],
    required: tuple[str, ...],
    commit_sha: str,
) -> CommitGateResult | None:
    by_name = {c.name: c for c in checks}
    relevant = tuple(by_name[n] for n in required if n in by_name) if required else checks
    failed = next((c for c in relevant if c.status == "FAIL"), None)
    if failed is not None:
        return CommitGateResult(
            status="FAILED",
            commit_sha=commit_sha,
            code=ERR_CI_FAILED,
            message=f"CI check '{failed.name}' failed for {commit_sha[:12]}",
            checks=checks,
        )
    if _has_missing_or_pending(relevant, by_name, required):
        return None
    return CommitGateResult(
        status="PASS",
        commit_sha=commit_sha,
        message=f"All CI checks passed for {commit_sha[:12]}",
        checks=relevant,
    )


def _deadline_gate_failure(
    last_checks: tuple[CommitCheck, ...],
    request: CommitGateRequest,
) -> CommitGateResult:
    seen = {c.name for c in last_checks}
    missing = bool(request.required_checks) and any(n not in seen for n in request.required_checks)
    if not last_checks or missing:
        return CommitGateResult(
            status="FAILED",
            commit_sha=request.commit_sha,
            code=ERR_CI_GATE_MISSING,
            message=f"Required CI check(s) missing for {request.commit_sha[:12]}",
            checks=last_checks,
        )
    return CommitGateResult(
        status="FAILED",
        commit_sha=request.commit_sha,
        code=ERR_CI_TIMEOUT,
        message=(
            f"CI checks timed out after {request.timeout_seconds}s for {request.commit_sha[:12]}"
        ),
        checks=last_checks,
    )


def evaluate_commit_ci_gate(
    provider: Any,
    request: CommitGateRequest,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> CommitGateResult:
    """Poll CI checks for exact ``commit_sha``; 0/pending/missing checks never pass."""
    deadline = clock() + max(0.0, float(request.timeout_seconds))
    last_checks: tuple[CommitCheck, ...] = ()
    while True:
        try:
            last_checks = _fetch_checks(provider, request.branch, request.commit_sha)
        except HostingError as exc:
            return CommitGateResult(
                status="FAILED",
                commit_sha=request.commit_sha,
                code=ERR_INTEGRATION_UNAVAILABLE,
                message=redact_text(str(exc)),
            )
        verdict = _evaluate_checks_once(last_checks, request.required_checks, request.commit_sha)
        if verdict is not None:
            return verdict
        remaining = deadline - clock()
        if remaining <= 0:
            break
        sleep(min(request.poll_interval_seconds, remaining))
    return _deadline_gate_failure(last_checks, request)
