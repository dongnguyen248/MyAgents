from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from asf.common.constants.errors import (
    ERR_CI_FAILED,
    ERR_CI_GATE_MISSING,
    ERR_CI_TIMEOUT,
    ERR_INTEGRATION_UNAVAILABLE,
)
from asf.contracts.models import AgentRequest
from asf.integrations.hosting.ci_gate import (
    CommitGateRequest,
    evaluate_commit_ci_gate,
    execute_run_pipeline,
)
from asf.integrations.hosting.github import GitHubProvider
from asf.integrations.hosting.gitlab import GitLabProvider
from asf.integrations.hosting.ports import (
    ChangeRequestRef,
    CommitCheck,
    HostingError,
    PipelineRef,
)
from asf.tools.changeset import ChangeSet, FileChange


class _StubProvider:
    def __init__(self, responses: list[tuple[CommitCheck, ...] | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def commit_checks(self, *, branch: str, commit_sha: str) -> tuple[CommitCheck, ...]:
        self.calls.append((branch, commit_sha))
        item = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        if isinstance(item, Exception):
            raise item
        return item


class _FakeClock:
    def __init__(self, step: float = 1.0) -> None:
        self.now = 0.0
        self._step = step

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(seconds, self._step)


class _StubHttp:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.requests: list[tuple[str, str]] = []

    def request(self, method: str, path: str, body: Any = None) -> Any:
        del body
        self.requests.append((method, path))
        return self._handler(method, path)


def test_evaluate_commit_ci_gate_passes_when_all_required_checks_pass() -> None:
    provider = _StubProvider(
        [
            (
                CommitCheck(name="lint", status="PASS", url="https://ci/1"),
                CommitCheck(name="test", status="PASS", url="https://ci/2"),
                CommitCheck(name="optional", status="RUNNING", url="https://ci/3"),
            )
        ]
    )
    req = CommitGateRequest(
        branch="asf/feat-1",
        commit_sha="abc123456789",
        required_checks=("lint", "test"),
        timeout_seconds=60,
    )
    res = evaluate_commit_ci_gate(provider, req)
    assert res.status == "PASS"
    assert res.commit_sha == "abc123456789"
    assert [c.name for c in res.checks] == ["lint", "test"]


def test_evaluate_commit_ci_gate_fails_immediately_on_failed_check() -> None:
    provider = _StubProvider([(CommitCheck(name="test", status="FAIL", url="https://ci/fail"),)])
    req = CommitGateRequest(branch="asf/feat-1", commit_sha="abc123456789", timeout_seconds=60)
    res = evaluate_commit_ci_gate(provider, req)
    assert res.status == "FAILED"
    assert res.code == ERR_CI_FAILED


def test_evaluate_commit_ci_gate_zero_checks_times_out_as_missing() -> None:
    clock = _FakeClock()
    provider = _StubProvider([()])
    req = CommitGateRequest(
        branch="asf/feat-1",
        commit_sha="abc123456789",
        timeout_seconds=5,
        poll_interval_seconds=2.0,
    )
    res = evaluate_commit_ci_gate(provider, req, clock=clock, sleep=clock.sleep)
    assert res.status == "FAILED"
    assert res.code == ERR_CI_GATE_MISSING


def test_evaluate_commit_ci_gate_missing_required_check_returns_missing() -> None:
    clock = _FakeClock()
    provider = _StubProvider([(CommitCheck(name="lint", status="PASS"),)])
    req = CommitGateRequest(
        branch="asf/feat-1",
        commit_sha="abc123456789",
        required_checks=("lint", "test"),
        timeout_seconds=4,
        poll_interval_seconds=2.0,
    )
    res = evaluate_commit_ci_gate(provider, req, clock=clock, sleep=clock.sleep)
    assert res.status == "FAILED"
    assert res.code == ERR_CI_GATE_MISSING


def test_evaluate_commit_ci_gate_pending_at_deadline_returns_timeout() -> None:
    clock = _FakeClock()
    provider = _StubProvider([(CommitCheck(name="test", status="RUNNING"),)])
    req = CommitGateRequest(
        branch="asf/feat-1",
        commit_sha="abc123456789",
        required_checks=("test",),
        timeout_seconds=4,
        poll_interval_seconds=2.0,
    )
    res = evaluate_commit_ci_gate(provider, req, clock=clock, sleep=clock.sleep)
    assert res.status == "FAILED"
    assert res.code == ERR_CI_TIMEOUT


def test_evaluate_commit_ci_gate_provider_error_returns_unavailable() -> None:
    provider = _StubProvider([HostingError("token=secret123 failed", status=503)])
    req = CommitGateRequest(branch="asf/feat-1", commit_sha="abc123456789", timeout_seconds=10)
    res = evaluate_commit_ci_gate(provider, req)
    assert res.status == "FAILED"
    assert res.code == ERR_INTEGRATION_UNAVAILABLE


def test_github_provider_commit_checks_combines_paginated_runs_and_statuses() -> None:
    page1 = [{"name": f"c{i}", "status": "completed", "conclusion": "success"} for i in range(100)]
    page2 = [{"name": "final", "status": "completed", "conclusion": "failure"}]

    def _handler(_method: str, path: str) -> Any:
        if "/check-runs" in path and path.endswith("page=1"):
            return {"total_count": 101, "check_runs": page1}
        if "/check-runs" in path and path.endswith("page=2"):
            return {"total_count": 101, "check_runs": page2}
        if "/statuses" in path and path.endswith("page=1"):
            return [{"context": "external/sec", "state": "success", "target_url": "https://sec"}]
        return []

    provider = GitHubProvider("https://api.github.com", "org", "repo", token=None)
    provider._http = _StubHttp(_handler)  # type: ignore[assignment]
    checks = provider.commit_checks(branch="asf/feat-1", commit_sha="deadbeef")
    assert len(checks) == 102
    names = {c.name for c in checks}
    assert "final" in names and "external/sec" in names


def test_github_provider_raises_on_incomplete_pagination() -> None:
    full_page = [
        {"name": f"c{i}", "status": "completed", "conclusion": "success"} for i in range(100)
    ]

    def _handler(_method: str, path: str) -> Any:
        if "/check-runs" in path:
            return {"total_count": 15000, "check_runs": full_page}
        return []

    provider = GitHubProvider("https://api.github.com", "org", "repo", token=None)
    provider._http = _StubHttp(_handler)  # type: ignore[assignment]
    with pytest.raises(HostingError):
        provider.commit_checks(branch="asf/feat-1", commit_sha="deadbeef")


def test_gitlab_provider_commit_checks_paginates_jobs_and_statuses() -> None:
    jobs_p1 = [
        {"name": f"j{i}", "status": "success", "web_url": "https://gl/j"} for i in range(100)
    ]
    jobs_p2 = [{"name": "lint", "status": "running", "web_url": "https://gl/j/2"}]

    def _handler(_method: str, path: str) -> Any:
        if "/pipelines?" in path:
            return [{"id": 77, "status": "success", "web_url": "https://gl/p/77"}]
        if "/pipelines/77/jobs" in path and path.endswith("page=1"):
            return jobs_p1
        if "/pipelines/77/jobs" in path and path.endswith("page=2"):
            return jobs_p2
        if "/statuses" in path and path.endswith("page=1"):
            return [{"name": "ext", "status": "success", "target_url": "https://gl/s"}]
        return []

    provider = GitLabProvider("https://gitlab.example/api/v4", "org/repo", token=None)
    provider._http = _StubHttp(_handler)  # type: ignore[assignment]
    checks = provider.commit_checks(branch="asf/feat-1", commit_sha="deadbeef")
    assert len(checks) == 102
    assert any(c.name == "lint" and c.status == "RUNNING" for c in checks)
    assert any(c.name == "ext" and c.status == "PASS" for c in checks)


def test_legacy_ci_path_with_target_branch_never_opens_cr_or_passes_missing_ci() -> None:
    class _LegacyFake:
        def __init__(self) -> None:
            self.opened = False

        def remote_branch_head(self, *, branch: str) -> str | None:
            return "a" * 40 if branch == "asf/t1-r1" else None

        def open_change_request(self, **_kw: Any) -> ChangeRequestRef:
            self.opened = True
            return ChangeRequestRef(id="1", url="https://cr/1", state="open", branch="b")

        def pipeline_status(
            self, *, branch: str, commit_sha: str | None = None
        ) -> PipelineRef | None:
            del branch, commit_sha
            return None

    provider = _LegacyFake()
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    req = AgentRequest(
        request_id="r1",
        task_id="t1",
        project_id="p1",
        workflow_id="w1",
        agent_id="ci",
        context={"targetBranch": "develop"},
        metadata={
            "branchName": "asf/t1-r1",
            "lastPushedCommitSha": "a" * 40,
            "pushedAt": (t0 - timedelta(seconds=200)).isoformat(),
        },
    )
    res = execute_run_pipeline(
        provider,  # type: ignore[arg-type]
        req,
        {
            "branch": "asf/t1-r1",
            "base_branch": "develop",
            "title": "t1",
            "description": "d",
            "changes": ChangeSet(
                changes=[FileChange(path="a.py", operation="create", content="x=1\n")]
            ),
        },
        lambda: t0,
    )
    assert provider.opened is False
    assert res.status == "FAILED"
    assert res.errors and res.errors[0].code == ERR_CI_GATE_MISSING
