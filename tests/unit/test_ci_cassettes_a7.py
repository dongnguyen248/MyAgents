"""Tests for A7: anonymized real-API cassettes for GitHub/GitLab + opt-in smoke."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from asf.integrations.hosting.github import GitHubProvider
from asf.integrations.hosting.gitlab import GitLabProvider
from asf.integrations.hosting.http import HttpResponse

_CASSETTES = Path(__file__).resolve().parents[1] / "fixtures" / "ci_cassettes"


def test_github_failed_jobs_against_anonymized_cassette() -> None:
    runs_body = (_CASSETTES / "github_runs.json").read_bytes()
    jobs_body = (_CASSETTES / "github_jobs.json").read_bytes()

    def _transport(method: str, url: str, _headers: Any, _body: Any) -> HttpResponse:
        if "/actions/runs?" in url:
            return HttpResponse(200, runs_body)
        if "/actions/runs/90012345/jobs" in url:
            return HttpResponse(200, jobs_body)
        return HttpResponse(404, b"{}")

    provider = GitHubProvider(
        api_base="https://api.github.com",
        owner="example-org",
        repo="example-repo",
        token="tok",
        transport=_transport,
    )
    jobs = provider.failed_jobs(
        branch="main", commit_sha="0123456789abcdef0123456789abcdef01234567"
    )
    assert len(jobs) == 1
    assert jobs[0].id == "7001"
    assert jobs[0].name == "unit-tests"
    assert (
        jobs[0].url == "https://github.com/example-org/example-repo/actions/runs/90012345/job/7001"
    )


def test_gitlab_failed_jobs_against_anonymized_cassette() -> None:
    pipelines_body = (_CASSETTES / "gitlab_pipelines.json").read_bytes()
    jobs_body = (_CASSETTES / "gitlab_jobs.json").read_bytes()

    def _transport(method: str, url: str, _headers: Any, _body: Any) -> HttpResponse:
        if "/pipelines?" in url:
            return HttpResponse(200, pipelines_body)
        if "/pipelines/55001/jobs" in url:
            return HttpResponse(200, jobs_body)
        return HttpResponse(404, b"[]")

    provider = GitLabProvider(
        api_base="https://gitlab.example.com/api/v4",
        project_path="group/project",
        token="tok",
        transport=_transport,
    )
    jobs = provider.failed_jobs(
        branch="main", commit_sha="0123456789abcdef0123456789abcdef01234567"
    )
    assert len(jobs) == 1
    assert jobs[0].id == "8801"
    assert jobs[0].stage == "test"
    assert jobs[0].url == "https://gitlab.example.com/group/project/-/jobs/8801"


@pytest.mark.skipif(
    os.getenv("ASF_RUN_SMOKE") != "1", reason="Set ASF_RUN_SMOKE=1 for live CI smoke"
)
def test_live_provider_ci_smoke() -> None:
    owner = os.environ["ASF_SMOKE_REPO_OWNER"]
    repo = os.environ["ASF_SMOKE_REPO_NAME"]
    sha = os.environ["ASF_SMOKE_COMMIT_SHA"]
    token = os.environ["GITHUB_TOKEN"]
    provider = GitHubProvider(
        api_base="https://api.github.com", owner=owner, repo=repo, token=token
    )
    jobs = provider.failed_jobs(branch="main", commit_sha=sha)
    assert isinstance(jobs, tuple)
