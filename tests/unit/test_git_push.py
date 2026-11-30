"""Unit tests for git-over-HTTPS push, dry-run, askpass, and TLS handling."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from asf.integrations.hosting.git_push import (
    create_askpass_script,
    dry_run_push,
    push_branch,
)
from asf.integrations.hosting.ports import HostingError


def test_askpass_script_reads_env_only_and_never_embeds_token(tmp_path: Path) -> None:
    secret = "example-token-value-4321"
    script = create_askpass_script(tmp_path)
    try:
        content = script.read_text(encoding="utf-8")
        assert secret not in content
        assert "ASF_GIT_ASKPASS_TOKEN" in content
        if sys.platform == "win32":
            assert script.suffix == ".cmd"
        else:
            assert script.suffix == ".sh"
            assert (os.stat(script).st_mode & 0o100) != 0
    finally:
        script.unlink(missing_ok=True)


def test_dry_run_push_passes_token_via_env_and_redacts_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "example-token-value-4321"
    seen_env: dict[str, str] = {}
    seen_args: list[str] = []

    def fake_run(cmd: list[str], **kwargs: object) -> object:
        seen_args.extend(cmd)
        env = kwargs.get("env")
        if isinstance(env, dict):
            seen_env.update(env)

        class _Proc:
            returncode = 128
            stdout = ""
            stderr = f"fatal: authentication failed for https://{secret}@gitlab.local/repo.git"

        return _Proc()

    monkeypatch.setattr("asf.integrations.hosting.git_push.subprocess.run", fake_run)
    with pytest.raises(HostingError) as exc_info:
        dry_run_push(
            worktree=tmp_path,
            remote_url="https://gitlab.local/group/repo.git",
            branch="asf/task-1-run-1",
            token=secret,
        )

    assert seen_env.get("ASF_GIT_ASKPASS_TOKEN") == secret
    assert "GIT_ASKPASS" in seen_env
    assert all(secret not in arg for arg in seen_args)
    assert secret not in str(exc_info.value)


def test_push_branch_fails_closed_on_self_signed_tls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_args: list[str] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> object:
        seen_args.extend(cmd)

        class _Proc:
            returncode = 128
            stdout = ""
            stderr = "fatal: unable to access: SSL certificate problem: self-signed certificate"

        return _Proc()

    monkeypatch.setattr("asf.integrations.hosting.git_push.subprocess.run", fake_run)
    with pytest.raises(HostingError) as exc_info:
        push_branch(
            worktree=tmp_path,
            remote_url="https://gitlab.local/group/repo.git",
            branch="asf/task-1-run-1",
            token="example-token-value-4321",
        )

    assert all("sslVerify=false" not in arg for arg in seen_args)
    assert "GIT_SSL_CAINFO" in str(exc_info.value) or "TLS" in str(exc_info.value)
    assert exc_info.value.retryable is False
