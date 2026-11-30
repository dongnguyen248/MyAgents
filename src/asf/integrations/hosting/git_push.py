"""Git-over-HTTPS push and dry-run helpers using transient GIT_ASKPASS."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from asf.agents._shared.security import redact_text
from asf.integrations.hosting.ports import HostingError, PushResult

__all__ = ["create_askpass_script", "dry_run_push", "push_branch"]

_GIT_TIMEOUT_SECONDS = 180
_ASKPASS_ENV_VAR = "ASF_GIT_ASKPASS_TOKEN"
_TLS_HINT = (
    "TLS certificate verification failed; configure a trusted CA bundle "
    "via GIT_SSL_CAINFO or SSL_CERT_FILE (TLS verification is never disabled)."
)


def _validate_remote_url(remote_url: str) -> str:
    parsed = urlsplit(remote_url)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise HostingError(f"Unsupported remote URL for git push: {remote_url!r}")
    if parsed.username or parsed.password:
        raise HostingError("Remote URL must not embed credentials")
    return remote_url


def _validate_branch_ref(branch: str) -> str:
    if not branch or branch.startswith("-") or any(ch.isspace() for ch in branch):
        raise HostingError(f"Unsafe branch ref: {branch!r}")
    return branch


def create_askpass_script(directory: Path) -> Path:
    """Create an executable GIT_ASKPASS helper reading the token from env."""
    if sys.platform == "win32":
        script = directory / "askpass.cmd"
        script.write_text(
            f'@echo off\r\nif "%~1"=="" exit /b 1\r\necho %{_ASKPASS_ENV_VAR}%\r\n',
            encoding="ascii",
        )
        return script
    script = directory / "askpass.sh"
    script.write_text(
        f"#!/bin/sh\nprintf '%s\\n' \"${_ASKPASS_ENV_VAR}\"\n",
        encoding="utf-8",
    )
    os.chmod(script, 0o700)
    return script


def _scrub_error(detail: str, token: str | None) -> str:
    cleaned = redact_text(detail)
    if token:
        cleaned = cleaned.replace(token, "[REDACTED]")
    return cleaned


def _classify_git_error(detail: str, token: str | None) -> HostingError:
    scrubbed = _scrub_error(detail, token)
    lowered = scrubbed.lower()
    if "ssl certificate" in lowered or "self-signed" in lowered or "certificate verify" in lowered:
        return HostingError(f"{_TLS_HINT} ({scrubbed})", retryable=False)
    return HostingError(scrubbed, retryable=False)


def _askpass_env(script: Path, token: str | None) -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = str(script)
    env[_ASKPASS_ENV_VAR] = token or ""
    return env


def _run_git_with_askpass(
    worktree: Path,
    args: list[str],
    token: str | None,
) -> str:
    temp_dir = Path(tempfile.mkdtemp(prefix="asf-askpass-"))
    try:
        script = create_askpass_script(temp_dir)
        proc = subprocess.run(
            ["git", "-C", str(worktree), "-c", "credential.helper=", *args],
            capture_output=True,
            text=True,
            errors="replace",
            env=_askpass_env(script, token),
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except OSError as error:
        raise HostingError(_scrub_error(f"Could not run git: {error}", token)) from None
    except subprocess.TimeoutExpired:
        raise HostingError("git push timed out", retryable=True) from None
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or "git command failed"
        raise _classify_git_error(detail, token)
    return proc.stdout


def dry_run_push(
    *,
    worktree: Path,
    remote_url: str,
    branch: str,
    token: str | None,
) -> None:
    """Verify git-over-HTTP write access via ``git push --dry-run``."""
    safe_url = _validate_remote_url(remote_url)
    safe_branch = _validate_branch_ref(branch)
    _run_git_with_askpass(
        worktree,
        ["push", "--dry-run", safe_url, f"HEAD:refs/heads/{safe_branch}"],
        token,
    )


def push_branch(
    *,
    worktree: Path,
    remote_url: str,
    branch: str,
    token: str | None,
) -> PushResult:
    """Push the worktree HEAD to ``branch`` without force-pushing."""
    safe_url = _validate_remote_url(remote_url)
    safe_branch = _validate_branch_ref(branch)
    _run_git_with_askpass(
        worktree,
        ["push", safe_url, f"HEAD:refs/heads/{safe_branch}"],
        token,
    )
    head_sha = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=_GIT_TIMEOUT_SECONDS,
        check=False,
    )
    return PushResult(branch=safe_branch, commit_sha=head_sha.stdout.strip())
