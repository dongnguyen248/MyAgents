"""GitLab adapter for the hosting port (REST API v4).

Works against gitlab.com and self-hosted instances: the API base is
derived from the repository URL (``https://<host>/api/v4``) and the
project is addressed by its URL-encoded path, so nested groups are
fine. Pushes use the Commits API — one atomic commit per change set,
no local clone needed. Authentication is a personal/project access
token sent as ``PRIVATE-TOKEN`` (never stored in the profile; the
factory resolves it from an environment variable).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from asf.integrations.hosting.ci_logs import (
    CI_LOG_TAIL_BYTES,
    MAX_CI_FAILED_JOBS,
    extract_log_excerpt,
)
from asf.integrations.hosting.ci_status import scrub_hosting_error
from asf.integrations.hosting.git_push import (
    dry_run_push,
    is_git_repository,
    push_branch,
    resolve_gitlab_remote_url,
)
from asf.integrations.hosting.http import JsonHttpClient, Transport
from asf.integrations.hosting.ports import (
    ChangeRequestRef,
    CommitCheck,
    FailedJob,
    HostingError,
    PipelineRef,
    PushResult,
)
from asf.tools.changeset import ChangeSet

__all__ = ["GitLabProvider"]

_ACTION_MAP = {"create": "create", "modify": "update", "delete": "delete"}

_PIPELINE_MAP = {
    "success": "PASS",
    "failed": "FAIL",
    "running": "RUNNING",
    "pending": "RUNNING",
    "preparing": "RUNNING",
    "created": "RUNNING",
    "waiting_for_resource": "RUNNING",
    "scheduled": "RUNNING",
    "manual": "RUNNING",
    "canceled": "UNKNOWN",
    "skipped": "UNKNOWN",
}


class GitLabProvider:
    def __init__(
        self,
        api_base: str,
        project_path: str,
        token: str | None,
        transport: Transport | None = None,
    ) -> None:
        headers = {"PRIVATE-TOKEN": token} if token else {}
        self._http = JsonHttpClient(api_base, headers, transport)
        self._project = quote(project_path, safe="")
        self._api_base = api_base
        self._raw_project_path = project_path
        self._token = token

    def verify_access(self, *, local_repo: Path | None = None) -> None:
        try:
            project = self._http.request("GET", f"/projects/{self._project}")
        except HostingError as error:
            raise scrub_hosting_error(error, self._token) from None
        _check_gitlab_write_level(project)
        if local_repo is None or not is_git_repository(local_repo):
            return
        remote_url = resolve_gitlab_remote_url(self._api_base, self._raw_project_path)
        if remote_url is None:
            raise HostingError(
                "Cannot derive GitLab git remote URL from API base",
                retryable=False,
            )
        dry_run_push(
            worktree=local_repo,
            remote_url=remote_url,
            branch="asf/preflight-access-check",
            token=self._token,
        )

    # -- writes ------------------------------------------------------------
    def push_branch(
        self,
        *,
        worktree: Path,
        branch: str,
        base_branch: str,
    ) -> PushResult:
        remote_url = resolve_gitlab_remote_url(self._api_base, self._raw_project_path)
        if remote_url is None:
            raise HostingError("Unable to resolve GitLab remote URL for branch push")
        return push_branch(
            worktree=worktree, remote_url=remote_url, branch=branch, token=self._token
        )

    def push_changeset(
        self,
        *,
        branch: str,
        base_branch: str,
        changes: ChangeSet,
        message: str,
    ) -> PushResult:
        actions: list[dict[str, Any]] = []
        for change in changes.changes:
            action: dict[str, Any] = {
                "action": _ACTION_MAP[change.operation],
                "file_path": change.path,
            }
            if change.content is not None:
                action["content"] = change.content
            actions.append(action)
        payload: dict[str, Any] = {
            "branch": branch,
            "start_branch": base_branch,
            "commit_message": message,
            "actions": actions,
        }
        try:
            data = self._http.request(
                "POST",
                f"/projects/{self._project}/repository/commits",
                payload,
            )
        except HostingError as error:
            if error.status != 400 or "already exists" not in str(error):
                raise
            # The branch is already there (a previous run pushed it):
            # commit on top of it instead of recreating it.
            payload.pop("start_branch")
            data = self._http.request(
                "POST",
                f"/projects/{self._project}/repository/commits",
                payload,
            )
        return PushResult(branch=branch, commit_sha=str(data["id"]))

    def open_change_request(
        self,
        *,
        branch: str,
        base_branch: str,
        title: str,
        description: str,
    ) -> ChangeRequestRef:
        existing = self._merge_requests(branch, state="opened")
        if existing:
            return _to_ref(existing[0])
        data = self._http.request(
            "POST",
            f"/projects/{self._project}/merge_requests",
            {
                "source_branch": branch,
                "target_branch": base_branch,
                "title": title,
                "description": description,
                "remove_source_branch": False,
            },
        )
        return _to_ref(data)

    # -- reads -------------------------------------------------------------
    def remote_branch_head(self, *, branch: str) -> str | None:
        encoded = quote(branch, safe="")
        try:
            data = self._http.request(
                "GET",
                f"/projects/{self._project}/repository/branches/{encoded}",
            )
        except HostingError as error:
            if error.status == 404:
                return None
            raise
        commit = data.get("commit") if isinstance(data, dict) else None
        sha = commit.get("id") if isinstance(commit, dict) else None
        return str(sha) if sha else None

    def change_request(self, *, branch: str) -> ChangeRequestRef | None:
        found = self._merge_requests(branch, state="all")
        return _to_ref(found[0]) if found else None

    def pipeline_status(
        self,
        *,
        branch: str,
        commit_sha: str | None = None,
    ) -> PipelineRef | None:
        params: dict[str, Any] = {"sha": commit_sha} if commit_sha else {"ref": branch}
        params["per_page"] = 10 if commit_sha else 1
        query = urlencode(params)
        data = self._http.request(
            "GET",
            f"/projects/{self._project}/pipelines?{query}",
        )
        if not isinstance(data, list) or not data:
            return None
        latest = _select_gitlab_pipeline(data, commit_sha)
        if latest is None:
            return None
        return PipelineRef(
            id=str(latest["id"]),
            status=_PIPELINE_MAP.get(str(latest.get("status")), "UNKNOWN"),
            url=str(latest.get("web_url", "")),
        )

    def _paginated_items(self, path_base: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page in range(1, 101):
            sep = "&" if "?" in path_base else "?"
            data = self._http.request("GET", f"{path_base}{sep}per_page=100&page={page}")
            if not isinstance(data, list) or not data:
                break
            items.extend(entry for entry in data if isinstance(entry, dict))
            if len(data) < 100:
                break
        else:
            raise HostingError("Incomplete GitLab pagination", retryable=True)
        return items

    def commit_checks(self, *, branch: str, commit_sha: str) -> tuple[CommitCheck, ...]:
        """Return paginated pipeline jobs and commit statuses for ``commit_sha``."""
        del branch
        query = urlencode({"sha": commit_sha, "order_by": "id", "sort": "desc", "per_page": 1})
        pipelines = self._http.request("GET", f"/projects/{self._project}/pipelines?{query}")
        checks: list[CommitCheck] = []
        latest = pipelines[0] if isinstance(pipelines, list) and pipelines else None
        if isinstance(latest, dict) and "id" in latest:
            jobs = self._paginated_items(f"/projects/{self._project}/pipelines/{latest['id']}/jobs")
            checks.extend(_gitlab_job_to_check(j) for j in jobs)
        statuses = self._paginated_items(
            f"/projects/{self._project}/repository/commits/{commit_sha}/statuses"
        )
        checks.extend(_gitlab_status_to_check(s) for s in statuses)
        if not checks and isinstance(latest, dict):
            status = _PIPELINE_MAP.get(str(latest.get("status")), "UNKNOWN")
            url = str(latest.get("web_url", ""))
            return (CommitCheck(name="pipeline", status=status, url=url),)
        return tuple(checks)

    def failed_jobs(self, *, branch: str, commit_sha: str) -> tuple[FailedJob, ...]:
        """Return up to MAX_CI_FAILED_JOBS failed GitLab jobs for ``commit_sha``."""
        del branch
        query = urlencode({"sha": commit_sha, "order_by": "id", "sort": "desc", "per_page": 1})
        pipelines = self._http.request("GET", f"/projects/{self._project}/pipelines?{query}")
        latest = pipelines[0] if isinstance(pipelines, list) and pipelines else None
        if not isinstance(latest, dict) or "id" not in latest:
            return ()
        jobs = self._paginated_items(
            f"/projects/{self._project}/pipelines/{latest['id']}/jobs?scope[]=failed"
        )
        return tuple(_gitlab_job_to_failed(j) for j in jobs[:MAX_CI_FAILED_JOBS])

    def job_log_tail(self, *, job_id: str, max_bytes: int = CI_LOG_TAIL_BYTES) -> str:
        """Fetch and redact bounded trace tail for one GitLab CI job."""
        text = self._http.request_text(
            "GET", f"/projects/{self._project}/jobs/{job_id}/trace", max_bytes=max_bytes
        )
        return extract_log_excerpt(text, max_bytes)

    def _merge_requests(self, branch: str, *, state: str) -> list[dict[str, Any]]:
        query = urlencode(
            {
                "source_branch": branch,
                "state": state,
                "order_by": "created_at",
                "sort": "desc",
                "per_page": 1,
            }
        )
        data = self._http.request(
            "GET",
            f"/projects/{self._project}/merge_requests?{query}",
        )
        return data if isinstance(data, list) else []


def _to_ref(data: dict[str, Any]) -> ChangeRequestRef:
    state = {"opened": "open", "merged": "merged", "closed": "closed"}.get(
        str(data.get("state")),
        "open",
    )
    return ChangeRequestRef(
        id=str(data.get("iid", "")),
        url=str(data.get("web_url", "")),
        state=state,
        branch=str(data.get("source_branch", "")),
    )


_MIN_GITLAB_WRITE_ACCESS = 30


def _check_gitlab_write_level(project: Any) -> None:
    if not isinstance(project, dict):
        return
    perms = project.get("permissions")
    if not isinstance(perms, dict):
        return
    levels: list[int] = []
    for key in ("project_access", "group_access"):
        entry = perms.get(key)
        if isinstance(entry, dict):
            lvl = entry.get("access_level")
            if isinstance(lvl, int):
                levels.append(lvl)
    if levels and max(levels) < _MIN_GITLAB_WRITE_ACCESS:
        raise HostingError(
            "GitLab token lacks Developer/push access (access_level < 30)",
            retryable=False,
        )


def _select_gitlab_pipeline(
    data: list[Any],
    commit_sha: str | None,
) -> dict[str, Any] | None:
    if commit_sha is None:
        return data[0] if isinstance(data[0], dict) else None
    for item in data:
        if isinstance(item, dict) and item.get("sha") == commit_sha:
            return item
    return None


def _gitlab_job_to_check(job: dict[str, Any]) -> CommitCheck:
    name = str(job.get("name") or job.get("id") or "job")
    url = str(job.get("web_url") or "")
    status = _PIPELINE_MAP.get(str(job.get("status")), "UNKNOWN")
    return CommitCheck(name=name, status=status, url=url)


def _gitlab_status_to_check(item: dict[str, Any]) -> CommitCheck:
    name = str(item.get("name") or item.get("context") or "status")
    url = str(item.get("target_url") or "")
    status = _PIPELINE_MAP.get(str(item.get("status")), "UNKNOWN")
    return CommitCheck(name=name, status=status, url=url)


def _gitlab_job_to_failed(job: dict[str, Any]) -> FailedJob:
    return FailedJob(
        id=str(job.get("id") or ""),
        name=str(job.get("name") or "job"),
        stage=str(job.get("stage") or ""),
        status="FAIL",
        url=str(job.get("web_url") or ""),
        started_at=str(job.get("started_at") or ""),
        finished_at=str(job.get("finished_at") or ""),
        failure_reason=str(job.get("failure_reason") or "failed"),
    )
