"""Bounded, redacted CI job log extraction and evidence collection (C1)."""

from __future__ import annotations

import re
from typing import Any, Final

from asf.agents._shared.security import redact_text, sanitize_url, scan_secrets
from asf.integrations.hosting.ports import FailedJob, HostingError

MAX_CI_FAILED_JOBS: Final[int] = 5
CI_LOG_TAIL_BYTES: Final[int] = 65_536
MAX_CI_LOG_TOTAL_BYTES: Final[int] = 262_144
_ERROR_WINDOW_BEFORE_LINES: Final[int] = 10
_ERROR_WINDOW_AFTER_LINES: Final[int] = 30
_ERROR_LINE_RE = re.compile(r"(?:^|\b)(?:ERROR|FAILED|Traceback|Exception|FATAL|AssertionError)\b")
_MARKER = "\n... [truncated middle of CI log] ...\n"


def sanitize_ci_log(raw_log: str) -> str:
    """Redact secrets and credential-bearing URLs while preserving file paths."""
    redacted = redact_text(raw_log)
    if scan_secrets(redacted, "ci.log"):
        redacted = redact_text(redacted)
    return redacted


def extract_log_excerpt(raw_log: str, max_bytes: int = CI_LOG_TAIL_BYTES) -> str:
    """Redact first, then keep error-context window + tail within ``max_bytes``."""
    redacted = sanitize_ci_log(raw_log)
    encoded = redacted.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return redacted
    lines = redacted.splitlines()
    err_idx = next((i for i, ln in enumerate(lines) if _ERROR_LINE_RE.search(ln)), None)
    if err_idx is None:
        return _utf8_tail(redacted, max_bytes)
    start = max(0, err_idx - _ERROR_WINDOW_BEFORE_LINES)
    end = min(len(lines), err_idx + _ERROR_WINDOW_AFTER_LINES)
    head_block = "\n".join(lines[start:end])
    head_budget = max_bytes // 2
    head_trimmed = _utf8_head(head_block, head_budget)
    marker_bytes = len(_MARKER.encode("utf-8"))
    tail_budget = max(0, max_bytes - len(head_trimmed.encode("utf-8")) - marker_bytes)
    tail_trimmed = _utf8_tail(redacted, tail_budget)
    if tail_trimmed in head_trimmed:
        return head_trimmed
    return f"{head_trimmed}{_MARKER}{tail_trimmed}" if tail_trimmed else head_trimmed


def collect_failed_job_evidence(
    provider: Any,
    *,
    branch: str,
    commit_sha: str,
) -> tuple[list[dict[str, Any]], bool]:
    """Read-only fetch of up to MAX_CI_FAILED_JOBS failed jobs and bounded log tails."""
    if provider is None or not hasattr(provider, "failed_jobs"):
        return [], True
    try:
        jobs: tuple[FailedJob, ...] = tuple(
            provider.failed_jobs(branch=branch, commit_sha=commit_sha)
        )[:MAX_CI_FAILED_JOBS]
    except (HostingError, OSError, TimeoutError):
        return [], True
    return _collect_job_logs(provider, jobs)


def _collect_job_logs(
    provider: Any,
    jobs: tuple[FailedJob, ...],
) -> tuple[list[dict[str, Any]], bool]:
    entries: list[dict[str, Any]] = []
    remaining_total = MAX_CI_LOG_TOTAL_BYTES
    logs_unavailable = False
    for job in jobs:
        excerpt = ""
        if remaining_total > 0 and hasattr(provider, "job_log_tail"):
            budget = min(CI_LOG_TAIL_BYTES, remaining_total)
            try:
                raw = provider.job_log_tail(job_id=job.id, max_bytes=budget)
                excerpt = extract_log_excerpt(raw, budget)
                remaining_total -= len(excerpt.encode("utf-8", errors="replace"))
            except (HostingError, OSError, TimeoutError):
                logs_unavailable = True
        entries.append(_job_dict(job, excerpt))
    return entries, logs_unavailable


def _job_dict(job: FailedJob, log_tail: str) -> dict[str, Any]:
    return {
        "id": str(job.id),
        "name": sanitize_ci_log(job.name),
        "stage": sanitize_ci_log(job.stage),
        "status": job.status,
        "url": sanitize_url(job.url),
        "failureReason": sanitize_ci_log(job.failure_reason),
        "logTail": log_tail,
    }


def retrigger_provider_pipeline(
    provider: Any,
    *,
    branch: str,
    commit_sha: str,
) -> Any:
    """Retrigger the latest failed pipeline/workflow run on GitHub or GitLab."""
    if provider is None:
        return None
    if hasattr(provider, "retrigger_pipeline"):
        return provider.retrigger_pipeline(branch=branch, commit_sha=commit_sha)
    if hasattr(provider, "_repo_path"):
        return _retrigger_github(provider, commit_sha)
    if hasattr(provider, "_project"):
        return _retrigger_gitlab(provider, commit_sha)
    return None


_GITHUB_ACTIVE_STATUSES = frozenset({"queued", "in_progress", "waiting", "pending", "requested"})
_GITLAB_ACTIVE_STATUSES = frozenset(
    {"running", "pending", "created", "waiting_for_resource", "preparing"}
)


def _post_retrigger(http: Any, path: str, scope_hint: str) -> Any:
    try:
        return http.request("POST", path)
    except HostingError as err:
        if err.status in (401, 403):
            raise HostingError(
                f"CI token lacks write scope ({scope_hint}) to retrigger pipeline",
                status=err.status,
                retryable=False,
            ) from None
        raise


def _retrigger_github(provider: Any, commit_sha: str) -> Any:
    from asf.integrations.hosting.ports import PipelineRef

    runs = provider._http.request(
        "GET", f"{provider._repo_path}/actions/runs?head_sha={commit_sha}&per_page=5"
    )
    run_list = runs.get("workflow_runs") if isinstance(runs, dict) else None
    latest = run_list[0] if isinstance(run_list, list) and run_list else None
    if not isinstance(latest, dict) or "id" not in latest:
        return None
    url = str(latest.get("html_url") or "")
    if str(latest.get("status") or "").lower() not in _GITHUB_ACTIVE_STATUSES:
        _post_retrigger(
            provider._http,
            f"{provider._repo_path}/actions/runs/{latest['id']}/rerun-failed-jobs",
            "actions:write",
        )
    return PipelineRef(id=str(latest["id"]), status="RUNNING", url=url)


def _retrigger_gitlab(provider: Any, commit_sha: str) -> Any:
    from urllib.parse import urlencode

    from asf.integrations.hosting.ports import PipelineRef

    query = urlencode({"sha": commit_sha, "order_by": "id", "sort": "desc", "per_page": 1})
    pipelines = provider._http.request("GET", f"/projects/{provider._project}/pipelines?{query}")
    latest = pipelines[0] if isinstance(pipelines, list) and pipelines else None
    if not isinstance(latest, dict) or "id" not in latest:
        return None
    url = str(latest.get("web_url") or "")
    if str(latest.get("status") or "").lower() not in _GITLAB_ACTIVE_STATUSES:
        retried = _post_retrigger(
            provider._http, f"/projects/{provider._project}/pipelines/{latest['id']}/retry", "api"
        )
        if isinstance(retried, dict) and retried.get("web_url"):
            url = str(retried["web_url"])
    return PipelineRef(id=str(latest["id"]), status="RUNNING", url=url)


def github_failed_jobs(
    http: Any,
    repo_path: str,
    commit_sha: str,
    fail_conclusions: frozenset[str],
) -> tuple[FailedJob, ...]:
    """Return up to MAX_CI_FAILED_JOBS failed GitHub Actions jobs for ``commit_sha``."""
    runs = http.request("GET", f"{repo_path}/actions/runs?head_sha={commit_sha}&per_page=10")
    run_list = runs.get("workflow_runs") if isinstance(runs, dict) else None
    if not isinstance(run_list, list) or not run_list:
        return ()
    jobs_out: list[FailedJob] = []
    for run in run_list:
        if isinstance(run, dict) and "id" in run:
            jobs_out.extend(_run_failed_jobs(http, repo_path, run["id"], fail_conclusions))
        if len(jobs_out) >= MAX_CI_FAILED_JOBS:
            break
    return tuple(jobs_out[:MAX_CI_FAILED_JOBS])


def _run_failed_jobs(
    http: Any,
    repo_path: str,
    run_id: Any,
    fail_conclusions: frozenset[str],
) -> list[FailedJob]:
    payload = http.request("GET", f"{repo_path}/actions/runs/{run_id}/jobs?per_page=100")
    jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
    return [
        _gh_failed_job(j)
        for j in jobs
        if isinstance(j, dict) and str(j.get("conclusion")) in fail_conclusions
    ]


def _gh_failed_job(job: dict[str, Any]) -> FailedJob:
    return FailedJob(
        id=str(job.get("id") or ""),
        name=str(job.get("name") or "job"),
        stage="actions",
        status="FAIL",
        url=str(job.get("html_url") or ""),
        started_at=str(job.get("started_at") or ""),
        finished_at=str(job.get("completed_at") or ""),
        failure_reason=str(job.get("conclusion") or "failure"),
    )


def _utf8_head(text: str, max_bytes: int) -> str:
    return text.encode("utf-8", errors="replace")[:max_bytes].decode("utf-8", errors="ignore")


def _utf8_tail(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    return text.encode("utf-8", errors="replace")[-max_bytes:].decode("utf-8", errors="ignore")
