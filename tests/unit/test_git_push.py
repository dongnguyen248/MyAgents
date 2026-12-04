"""Unit tests for git-over-HTTPS push, dry-run, askpass, and TLS handling."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from asf.integrations.hosting.git_push import (
    _validate_remote_url,
    create_askpass_script,
    dry_run_push,
    is_git_repository,
    push_branch,
)
from asf.integrations.hosting.ports import HostingError


def test_invalid_remote_url_is_not_in_error() -> None:
    private = "private-remote-marker"
    with pytest.raises(HostingError) as caught:
        _validate_remote_url(private)
    assert private not in str(caught.value)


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
    assert "TLS certificate verification failed; configure a trusted CA bundle" in str(
        exc_info.value
    )
    assert "GIT_SSL_CAINFO" in str(exc_info.value)
    assert exc_info.value.retryable is False


def test_push_branch_success_uses_safe_refspec_and_no_force(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    seen_envs: list[dict[str, str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> object:
        calls.append(cmd)
        env = kwargs.get("env")
        if isinstance(env, dict):
            seen_envs.append(env)

        class _Proc:
            returncode = 0
            stdout = "deadbeef1234\n" if "rev-parse" in cmd else ""
            stderr = ""

        return _Proc()

    monkeypatch.setattr("asf.integrations.hosting.git_push.subprocess.run", fake_run)
    result = push_branch(
        worktree=tmp_path,
        remote_url="http://gitlab.local:8080/group/repo.git",
        branch="asf/task-1-run-1",
        token="example-token-value-4321",
    )
    assert result.branch == "asf/task-1-run-1"
    assert result.commit_sha == "deadbeef1234"
    push_cmd = calls[0]
    assert "HEAD:refs/heads/asf/task-1-run-1" in push_cmd
    assert "--force" not in push_cmd and "-f" not in push_cmd
    assert not any(arg.startswith("+") for arg in push_cmd)
    assert "credential.helper=" in push_cmd
    assert seen_envs[0].get("GIT_TERMINAL_PROMPT") == "0"


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://user:pass@gitlab.local/group/repo.git",
        "https://user@gitlab.local/group/repo.git",
        "file:///tmp/repo.git",
        "ssh://git@gitlab.local/group/repo.git",
    ],
)
def test_push_rejects_userinfo_and_non_http_schemes(
    tmp_path: Path,
    bad_url: str,
) -> None:
    with pytest.raises(HostingError):
        dry_run_push(
            worktree=tmp_path,
            remote_url=bad_url,
            branch="asf/task-1-run-1",
            token="example-token-value-4321",
        )


@pytest.mark.parametrize(
    "bad_branch",
    [
        "",
        "-bad",
        "/bad",
        "bad/",
        "bad.",
        "bad.lock",
        "a..b",
        "a//b",
        "a@{b}",
        "a b",
        "a~b",
        "a^b",
        "a:b",
        "a?b",
        "a*b",
        "a[b",
        "a\\b",
        "a\x01b",
        ".hidden",
        "a/.hidden",
        "@",
    ],
)
def test_push_rejects_invalid_branch_refs(tmp_path: Path, bad_branch: str) -> None:
    with pytest.raises(HostingError):
        dry_run_push(
            worktree=tmp_path,
            remote_url="https://gitlab.local/group/repo.git",
            branch=bad_branch,
            token="example-token-value-4321",
        )


@pytest.mark.parametrize("rev_mode", ["nonzero", "empty", "oserror", "timeout"])
def test_push_branch_rev_parse_failures_raise_hosting_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rev_mode: str,
) -> None:
    import subprocess

    secret = "example-token-value-4321"

    def fake_run(cmd: list[str], **_kwargs: object) -> object:
        if "rev-parse" in cmd:
            if rev_mode == "oserror":
                raise OSError(f"boom {secret}")
            if rev_mode == "timeout":
                raise subprocess.TimeoutExpired(cmd, 10)

            class _FailRev:
                returncode = 1 if rev_mode == "nonzero" else 0
                stdout = "" if rev_mode == "empty" else ""
                stderr = f"err {secret}" if rev_mode == "nonzero" else ""

            return _FailRev()

        class _OkPush:
            returncode = 0
            stdout = ""
            stderr = ""

        return _OkPush()

    monkeypatch.setattr("asf.integrations.hosting.git_push.subprocess.run", fake_run)
    with pytest.raises(HostingError) as exc_info:
        push_branch(
            worktree=tmp_path,
            remote_url="https://gitlab.local/group/repo.git",
            branch="asf/task-1-run-1",
            token=secret,
        )
    assert secret not in str(exc_info.value)


def test_dry_run_push_timeout_raises_neutral_retryable_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    def fake_timeout(cmd: list[str], **_kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd, 10)

    monkeypatch.setattr("asf.integrations.hosting.git_push.subprocess.run", fake_timeout)
    with pytest.raises(HostingError) as exc_info:
        dry_run_push(
            worktree=tmp_path,
            remote_url="https://gitlab.local/group/repo.git",
            branch="asf/task-1-run-1",
            token="example-token-value-4321",
        )
    assert str(exc_info.value) == "git command timed out"
    assert exc_info.value.retryable is True


def test_is_git_repository_checks_subprocess_and_handles_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    assert is_git_repository(None) is False
    assert is_git_repository(tmp_path / "missing") is False

    def fake_ok(cmd: list[str], **_kwargs: object) -> object:
        assert cmd == ["git", "-C", str(tmp_path), "rev-parse", "--git-dir"]

        class _Proc:
            returncode = 0

        return _Proc()

    monkeypatch.setattr("asf.integrations.hosting.git_push.subprocess.run", fake_ok)
    assert is_git_repository(tmp_path) is True

    def fake_nonzero(_cmd: list[str], **_kwargs: object) -> object:
        class _Proc:
            returncode = 128

        return _Proc()

    monkeypatch.setattr("asf.integrations.hosting.git_push.subprocess.run", fake_nonzero)
    assert is_git_repository(tmp_path) is False

    def fake_oserror(_cmd: list[str], **_kwargs: object) -> object:
        raise OSError("no git")

    monkeypatch.setattr("asf.integrations.hosting.git_push.subprocess.run", fake_oserror)
    assert is_git_repository(tmp_path) is False

    def fake_timeout(cmd: list[str], **_kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd, 10)

    monkeypatch.setattr("asf.integrations.hosting.git_push.subprocess.run", fake_timeout)
    assert is_git_repository(tmp_path) is False
