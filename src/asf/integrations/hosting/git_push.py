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

__all__ = [
    "create_askpass_script",
    "dry_run_push",
    "is_git_repository",
    "push_branch",
    "resolve_github_remote_url",
    "resolve_gitlab_remote_url",
]

_GIT_TIMEOUT_SECONDS = 180
_ASKPASS_ENV_VAR = "ASF_GIT_ASKPASS_TOKEN"
_FORBIDDEN_REF_CHARS = frozenset("~^:?*[\\")
_FORBIDDEN_REF_SUBSTRINGS = ("..", "//", "@{")
_ASCII_CONTROL_MAX = 0x20
_ASCII_DEL = 0x7F
_TLS_HINT = (
    "TLS certificate verification failed; configure a trusted CA bundle "
    "via GIT_SSL_CAINFO or SSL_CERT_FILE (TLS verification is never disabled)."
)


def resolve_gitlab_remote_url(api_base: str, project_path: str) -> str | None:
    """Derive GitLab git-over-HTTP remote URL from API base and raw project path."""
    base = api_base.rstrip("/")
    if not base.endswith("/api/v4") or not project_path.strip("/"):
        return None
    origin = base[: -len("/api/v4")]
    return f"{origin}/{project_path.strip('/')}.git"


def resolve_github_remote_url(api_base: str, owner: str, repo: str) -> str | None:
    """Derive GitHub / GHE git-over-HTTP remote URL from API base."""
    base = api_base.rstrip("/")
    if not owner or not repo:
        return None
    if base == "https://api.github.com":
        return f"https://github.com/{owner}/{repo}.git"
    if base.endswith("/api/v3"):
        origin = base[: -len("/api/v3")]
        return f"{origin}/{owner}/{repo}.git"
    return None


def is_git_repository(path: Path | None) -> bool:
    """Return True when ``path`` is a valid git repository."""
    if path is None or not path.is_dir():
        return False
    try:
        proc = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--git-dir"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _validate_remote_url(remote_url: str) -> str:
    parsed = urlsplit(remote_url)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise HostingError(f"Unsupported remote URL for git push: {remote_url!r}")
    if parsed.username or parsed.password:
        raise HostingError("Remote URL must not embed credentials")
    return remote_url


def _has_forbidden_ref_char(branch: str) -> bool:
    return any(
        ch.isspace()
        or ord(ch) < _ASCII_CONTROL_MAX
        or ord(ch) == _ASCII_DEL
        or ch in _FORBIDDEN_REF_CHARS
        for ch in branch
    )


def _validate_branch_ref(branch: str) -> str:
    invalid_edge = (
        not branch
        or branch == "@"
        or branch.startswith(("-", "/"))
        or branch.endswith(("/", ".", ".lock"))
    )
    if (
        invalid_edge
        or any(sub in branch for sub in _FORBIDDEN_REF_SUBSTRINGS)
        or _has_forbidden_ref_char(branch)
        or any(part.startswith(".") for part in branch.split("/"))
    ):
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
        raise HostingError("git command timed out", retryable=True) from None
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


def _read_head_sha(worktree: Path, token: str | None) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(worktree), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except OSError as error:
        raise HostingError(_scrub_error(f"Could not read HEAD sha: {error}", token)) from None
    except subprocess.TimeoutExpired:
        raise HostingError("git command timed out", retryable=True) from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or "git rev-parse HEAD failed"
        raise HostingError(_scrub_error(detail, token), retryable=False)
    sha = proc.stdout.strip()
    if not sha:
        raise HostingError("git rev-parse HEAD returned empty SHA", retryable=False)
    return sha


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
    return PushResult(branch=safe_branch, commit_sha=_read_head_sha(worktree, token))
