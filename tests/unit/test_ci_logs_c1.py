from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from asf.integrations.hosting.ci_logs import (
    CI_LOG_TAIL_BYTES,
    MAX_CI_FAILED_JOBS,
    collect_failed_job_evidence,
    extract_log_excerpt,
    retrigger_provider_pipeline,
)
from asf.integrations.hosting.github import GitHubProvider
from asf.integrations.hosting.gitlab import GitLabProvider
from asf.integrations.hosting.http import HttpResponse
from asf.integrations.hosting.ports import HostingError


class _FakeTransport:
    def __init__(self, routes: dict[tuple[str, str], HttpResponse]) -> None:
        self._routes = routes
        self.calls: list[tuple[str, str]] = []

    def __call__(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
    ) -> HttpResponse:
        _ = (headers, body)
        self.calls.append((method, url))
        if (method, url) in self._routes:
            return self._routes[(method, url)]
        for (m, prefix), resp in self._routes.items():
            if m == method and url.startswith(prefix):
                return resp
        return HttpResponse(404, b'{"message": "not found"}')


def test_github_failed_jobs_log_tail_and_retrigger() -> None:
    base = "https://api.github.com/repos/o/r"
    routes = {
        ("GET", f"{base}/actions/runs?head_sha=abc123"): HttpResponse(
            200,
            json.dumps(
                {"workflow_runs": [{"id": 10, "html_url": "https://gh/r/actions/runs/10"}]}
            ).encode(),
        ),
        ("GET", f"{base}/actions/runs/10/jobs?per_page=100"): HttpResponse(
            200,
            json.dumps(
                {
                    "jobs": [
                        {
                            "id": 101 + i,
                            "name": f"test-{i}",
                            "conclusion": "failure",
                            "html_url": f"https://gh/job/{i}",
                        }
                        for i in range(7)
                    ]
                }
            ).encode(),
        ),
        ("GET", f"{base}/actions/jobs/101/logs"): HttpResponse(
            200,
            b"line 1\nFAILED tests/unit/test_a.py::test_x\n" + b"z" * 100,
        ),
        ("POST", f"{base}/actions/runs/10/rerun-failed-jobs"): HttpResponse(201, b"{}"),
    }
    provider = GitHubProvider("https://api.github.com", "o", "r", None, _FakeTransport(routes))
    jobs = provider.failed_jobs(branch="feat/x", commit_sha="abc123")
    assert len(jobs) == MAX_CI_FAILED_JOBS
    assert jobs[0].id == "101"
    excerpt = provider.job_log_tail(job_id="101")
    assert "FAILED tests/unit/test_a.py::test_x" in excerpt
    retried = retrigger_provider_pipeline(provider, branch="feat/x", commit_sha="abc123")
    assert retried is not None and retried.status == "RUNNING"


def test_gitlab_failed_jobs_log_tail_and_retrigger() -> None:
    base = "https://gitlab.example/api/v4/projects/o%2Fr"
    routes = {
        ("GET", f"{base}/pipelines?"): HttpResponse(
            200,
            json.dumps([{"id": 55, "web_url": "https://gitlab.example/p/55"}]).encode(),
        ),
        ("GET", f"{base}/pipelines/55/jobs?scope[]=failed"): HttpResponse(
            200,
            json.dumps(
                [{"id": 901, "name": "pytest", "stage": "test", "web_url": "https://gl/j/901"}]
            ).encode(),
        ),
        ("GET", f"{base}/jobs/901/trace"): HttpResponse(200, b"ERROR: pytest failed\n"),
        ("POST", f"{base}/pipelines/55/retry"): HttpResponse(
            201, json.dumps({"id": 55, "web_url": "https://gitlab.example/p/55"}).encode()
        ),
    }
    provider = GitLabProvider("https://gitlab.example/api/v4", "o/r", None, _FakeTransport(routes))
    jobs = provider.failed_jobs(branch="feat/x", commit_sha="abc123")
    assert len(jobs) == 1
    assert jobs[0].id == "901"
    assert "ERROR: pytest failed" in provider.job_log_tail(job_id="901")
    retried = retrigger_provider_pipeline(provider, branch="feat/x", commit_sha="abc123")
    assert retried is not None and retried.status == "RUNNING"


def test_extract_log_excerpt_redacts_secrets_and_preserves_long_paths() -> None:
    gh_tok = "ghp_" + "A" * 36
    gl_tok = "glpat-" + "B" * 20
    aws_tok = "AKIA" + "1" * 16
    long_path = "src/asf/very/deeply/nested/module/path/ci_push_state.py"
    raw = (
        f"Cloning https://user:supersecretpass@example.com/repo.git\n"
        f"token={gh_tok} gl={gl_tok} aws={aws_tok}\n"
        f"FAILED {long_path}:42\n"
        + ("padding line\n" * 6000)
    )
    excerpt = extract_log_excerpt(raw, max_bytes=CI_LOG_TAIL_BYTES)
    assert len(excerpt.encode("utf-8")) <= CI_LOG_TAIL_BYTES
    assert "A" * 36 not in excerpt
    assert "B" * 20 not in excerpt
    assert "1" * 16 not in excerpt
    assert "supersecretpass" not in excerpt
    assert long_path in excerpt


def test_collect_failed_job_evidence_network_failure_degrades_gracefully() -> None:
    class _BrokenProvider:
        def failed_jobs(self, *, branch: str, commit_sha: str) -> Any:
            _ = (branch, commit_sha)
            raise HostingError("timeout", retryable=True)

    entries, unavailable = collect_failed_job_evidence(
        _BrokenProvider(), branch="feat/x", commit_sha="abc"
    )
    assert entries == []
    assert unavailable is True
