"""Opt-in integration smoke test against a live/local GitLab instance.

Run explicitly with ``ASF_RUN_SMOKE=1`` in the process environment::

    $env:ASF_RUN_SMOKE = "1"
    pytest tests/integration/test_gitlab_smoke.py -v -rA

Connection variables (``ASF_SMOKE_GITLAB_URL``, ``ASF_SMOKE_GITLAB_TOKEN``,
``ASF_SMOKE_GITLAB_RO_TOKEN``) are loaded from ``.env`` if not already set.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit

import pytest

from asf.integrations.hosting.git_push import create_askpass_script, push_branch
from asf.integrations.hosting.gitlab import GitLabProvider
from asf.integrations.hosting.http import JsonHttpClient
from asf.integrations.hosting.ports import HostingError
from tests.integration._smoke_env import validate_smoke_vars

_ENV_VARS = (
    "ASF_SMOKE_GITLAB_URL",
    "ASF_SMOKE_GITLAB_TOKEN",
    "ASF_SMOKE_GITLAB_RO_TOKEN",
)


def _gitlab_coords(repo_url: str) -> tuple[str, str]:
    parsed = urlsplit(repo_url.strip())
    path = parsed.path.strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    return f"{parsed.scheme}://{parsed.netloc}/api/v4", path


def _run_git(cwd: Path, args: list[str], token: str | None = None) -> str:
    temp_dir = Path(tempfile.mkdtemp(prefix="asf-smoke-askpass-"))
    try:
        env = dict(os.environ)
        if token is not None:
            script = create_askpass_script(temp_dir)
            env["GIT_TERMINAL_PROMPT"] = "0"
            env["GIT_ASKPASS"] = str(script)
            env["ASF_GIT_ASKPASS_TOKEN"] = token
        proc = subprocess.run(
            ["git", "-C", str(cwd), "-c", "credential.helper=", *args],
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            raise AssertionError(f"git {args[:2]} failed (exit {proc.returncode})")
        return proc.stdout
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_gitlab_local_smoke_write_ro_and_push(tmp_path: Path) -> None:
    if os.environ.get("ASF_RUN_SMOKE") != "1":
        pytest.skip("Set ASF_RUN_SMOKE=1 to run local GitLab integration smoke test")
    problems = validate_smoke_vars(_ENV_VARS)
    if problems:
        pytest.skip(f"Missing/invalid smoke env var(s): {', '.join(problems)}")

    repo_url = os.environ["ASF_SMOKE_GITLAB_URL"].strip()
    rw_token = os.environ["ASF_SMOKE_GITLAB_TOKEN"].strip()
    ro_token = os.environ["ASF_SMOKE_GITLAB_RO_TOKEN"].strip()
    api_base, project_path = _gitlab_coords(repo_url)

    rw_provider = GitLabProvider(api_base, project_path, rw_token)
    ro_provider = GitLabProvider(api_base, project_path, ro_token)

    clone_dir = tmp_path / "repo"
    clone_dir.mkdir()
    _run_git(tmp_path, ["clone", repo_url, str(clone_dir)], token=rw_token)

    smoke_branch = f"asf/smoke-{uuid.uuid4().hex[:8]}"
    try:
        rw_provider.verify_access(local_repo=clone_dir)
        with pytest.raises(HostingError):
            ro_provider.verify_access(local_repo=clone_dir)

        (clone_dir / ".asf-smoke.txt").write_text(f"{smoke_branch}\n", encoding="utf-8")
        _run_git(clone_dir, ["add", ".asf-smoke.txt"])
        _run_git(
            clone_dir,
            [
                "-c",
                "user.name=ASF Smoke",
                "-c",
                "user.email=smoke@localhost",
                "commit",
                "-m",
                f"smoke: {smoke_branch}",
            ],
        )
        pushed = push_branch(
            worktree=clone_dir,
            remote_url=repo_url,
            branch=smoke_branch,
            token=rw_token,
        )
        assert rw_provider.remote_branch_head(branch=smoke_branch) == pushed.commit_sha
    finally:
        client = JsonHttpClient(api_base, {"PRIVATE-TOKEN": rw_token})
        encoded_proj = quote(project_path, safe="")
        encoded_branch = quote(smoke_branch, safe="")
        with contextlib.suppress(HostingError):
            client.request(
                "DELETE",
                f"/projects/{encoded_proj}/repository/branches/{encoded_branch}",
            )
