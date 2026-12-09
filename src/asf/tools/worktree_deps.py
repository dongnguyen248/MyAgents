"""Dependency setup for isolated worktrees before running scoped test commands."""

from __future__ import annotations

import subprocess
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from asf.agents._shared.security import redact_text
from asf.tools.ports import CommandSpec, SandboxApplyError
from asf.tools.sandbox_python import resolve_command_cwd, resolve_spawn_argv

DEFAULT_DEPENDENCY_TIMEOUT_SECONDS = 180
_MAX_FAILURE_DETAIL_CHARS = 400


def ensure_worktree_dependencies(
    root: Path,
    commands: Sequence[CommandSpec],
    env: Mapping[str, str],
    *,
    changed_paths: Collection[str] = (),
) -> None:
    """Install Node dependencies via ``npm ci`` in declared ``cwd`` dirs when missing."""
    seen: set[Path] = set()
    changed = {p.replace("\\", "/").lstrip("./") for p in changed_paths}
    for spec in commands:
        if spec.cwd is None:
            continue
        try:
            workdir = resolve_command_cwd(root, spec)
        except (FileNotFoundError, ValueError):
            continue
        if workdir in seen:
            continue
        seen.add(workdir)
        _install_npm_if_needed(workdir, spec, env, changed)


def _install_npm_if_needed(
    workdir: Path,
    spec: CommandSpec,
    env: Mapping[str, str],
    changed: set[str],
) -> None:
    lockfile = workdir / "package-lock.json"
    if not lockfile.is_file():
        return
    cwd_norm = (spec.cwd or "").replace("\\", "/").strip("/")
    lock_rel = f"{cwd_norm}/package-lock.json" if cwd_norm else "package-lock.json"
    if (workdir / "node_modules").is_dir() and lock_rel not in changed:
        return
    _run_npm_ci(workdir, spec, env)


def _setup_error(spec: CommandSpec, msg: str, reason: str) -> SandboxApplyError:
    return SandboxApplyError(
        msg,
        command=spec,
        details={"dependencySetup": True, "cwd": spec.cwd, "reason": reason},
    )


def _run_npm_ci(workdir: Path, spec: CommandSpec, env: Mapping[str, str]) -> None:
    argv = resolve_spawn_argv(["npm", "ci"], env, None, cwd=workdir)
    timeout = min(DEFAULT_DEPENDENCY_TIMEOUT_SECONDS, max(spec.timeout_seconds, 1))
    try:
        proc = subprocess.run(  # noqa: S603
            argv,
            cwd=workdir,
            env=dict(env),
            shell=False,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        msg = f"Dependency setup (npm ci) timed out after {timeout}s in '{spec.cwd}'"
        raise _setup_error(spec, msg, "TIMEOUT") from None
    except OSError as error:
        msg = (
            f"Dependency setup (npm ci) failed to start in '{spec.cwd}': {redact_text(str(error))}"
        )
        raise _setup_error(spec, msg, type(error).__name__) from None
    if proc.returncode != 0:
        detail = _failure_tail(proc.stderr or proc.stdout)
        msg = f"Dependency setup (npm ci) failed in '{spec.cwd}' (exit {proc.returncode}): {detail}"
        raise _setup_error(spec, msg, f"EXIT_{proc.returncode}") from None


def _failure_tail(raw: bytes) -> str:
    text = redact_text(raw.decode("utf-8", errors="replace")).strip()
    if not text:
        return "no output"
    return text[-_MAX_FAILURE_DETAIL_CHARS:]
