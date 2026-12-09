"""Trusted operator Python-interpreter resolution for LocalSandbox."""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from asf.tools.ports import safe_command_name

_MODE_INHERIT = "inherit"
_MODE_BACKEND = "backend"
_MISSING_MODULE_RE = re.compile(r"No module named ['\"]([^'\"]+)['\"]")
_MAX_MISSING_MODULES = 32
_TAIL_OVERLAP = 128


def is_bare_python(executable: str) -> bool:
    """Recognize Python commands eligible for the configured interpreter."""
    return executable.lower() in {"python", "python.exe", "python3", "python3.exe"}


def command_executable(executable: str, configured: str | None, env: Mapping[str, str]) -> str:
    if not is_bare_python(executable):
        return executable
    if configured:
        return configured
    if os.name == "nt":
        path = next((value for key, value in env.items() if key.upper() == "PATH"), "")
        return shutil.which(executable, path=path) or executable
    return executable


def scan_missing_modules_chunk(
    chunk: bytes,
    tail: str,
    seen: list[str],
) -> tuple[str, bool]:
    """Incrementally collect top-level missing module names across capped pipe chunks."""
    text = tail + chunk.decode("utf-8", errors="replace")
    truncated = False
    for match in _MISSING_MODULE_RE.finditer(text):
        mod = match.group(1).split(".")[0]
        if mod and mod not in seen:
            if len(seen) >= _MAX_MISSING_MODULES:
                truncated = True
                break
            seen.append(mod)
    return text[-_TAIL_OVERLAP:], truncated


def build_command_result(
    spec_argv0: str,
    returncode: int | None,
    readers: Sequence[Any],
    meta: Mapping[str, Any],
) -> Any:
    """Assemble a CommandResult from drained pipe readers and Python metadata."""
    from asf.tools.ports import CommandResult

    interp, interp_src = python_command_info(
        spec_argv0, meta.get("python_executable"), meta.get("python_source", ""), os.environ
    )
    mods = tuple(dict.fromkeys((*readers[0].missing_modules, *readers[1].missing_modules)))
    return CommandResult(
        exit_code=returncode if returncode is not None else -1,
        stdout=bytes(readers[0].buffer).decode("utf-8", errors="replace"),
        stderr=bytes(readers[1].buffer).decode("utf-8", errors="replace"),
        duration_ms=int(meta["duration_ms"]),
        timed_out=bool(meta["timed_out"]),
        stdout_truncated=readers[0].truncated,
        stderr_truncated=readers[1].truncated,
        interpreter=interp,
        interpreter_source=interp_src,
        missing_modules=mods,
        missing_modules_truncated=(readers[0].missing_truncated or readers[1].missing_truncated),
    )


def python_command_info(
    argv0: str,
    configured: str | None,
    source: str,
    env: Mapping[str, str],
) -> tuple[str, str]:
    """Return resolved interpreter path and source label when argv0 is a Python command."""
    if not is_bare_python(argv0):
        return "", ""
    exe = command_executable(argv0, configured, env)
    resolved_source = source if configured else "PATH"
    return exe, resolved_source


def _validate_interpreter_path(raw: str, project_id: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith(("\\\\", "//")):
        raise ValueError(
            f"Project {project_id}: configuration.sandboxPython must not be a UNC path",
        )
    candidate = Path(cleaned)
    if candidate.is_symlink():
        raise ValueError(
            f"Project {project_id}: configuration.sandboxPython must not be a symlink",
        )
    if not candidate.is_absolute() or candidate.is_dir() or not candidate.is_file():
        raise ValueError(
            f"Project {project_id}: configuration.sandboxPython "
            "must be an existing absolute interpreter path",
        )
    if os.name != "nt" and not os.access(candidate, os.X_OK):
        raise ValueError(
            f"Project {project_id}: configuration.sandboxPython must be executable",
        )
    return os.path.normpath(str(candidate))


def resolve_sandbox_python(raw: object, *, project_id: str) -> str | None:
    """Resolve ``configuration.sandboxPython`` to an interpreter path or None."""
    if raw is None or raw == _MODE_INHERIT:
        return None
    if raw == _MODE_BACKEND:
        return sys.executable
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(
            f"Project {project_id}: configuration.sandboxPython must be "
            "'inherit', 'backend', or an absolute file path",
        )
    return _validate_interpreter_path(raw, project_id)


def _python_bin_dirs(python_executable: str) -> list[str]:
    if "\\" in python_executable or (len(python_executable) > 1 and python_executable[1] == ":"):
        parent = os.path.dirname(python_executable)
        return [parent] if parent else []
    parent = posixpath.dirname(python_executable)
    return [parent] if parent else []


def prepend_python_path(env: dict[str, str], python_executable: str | None) -> dict[str, str]:
    """Prepend the configured Python interpreter directory to PATH in ``env``."""
    if not python_executable:
        return env
    dirs = _python_bin_dirs(python_executable)
    if not dirs:
        return env
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    existing = env.get(path_key, "")
    prefix = os.pathsep.join(dirs)
    env[path_key] = f"{prefix}{os.pathsep}{existing}" if existing else prefix
    return env


def _has_path_sep(value: str) -> bool:
    return any(sep in value for sep in (os.path.sep, "/", "\\"))


def _is_within(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _filtered_path(path_val: str, cwd: Path | None) -> str:
    if cwd is None:
        return path_val
    parts: list[str] = []
    for entry in path_val.split(os.pathsep):
        cleaned = entry.strip()
        if not cleaned or cleaned in (".", "./", ".\\"):
            continue
        if _is_within(Path(cleaned), cwd):
            continue
        parts.append(entry)
    return os.pathsep.join(parts)


def _which_outside_cwd(cmd: str, env: Mapping[str, str], cwd: Path | None) -> str | None:
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    safe_path = _filtered_path(env.get(path_key, ""), cwd)
    resolved = shutil.which(cmd, path=safe_path) if safe_path else None
    if resolved and cwd is not None and _is_within(Path(resolved), cwd):
        raise ValueError(f"Refusing to execute {safe_command_name(cmd)!r} from working directory")
    return resolved


def resolve_spawn_argv(
    argv: list[str],
    env: Mapping[str, str],
    python_executable: str | None,
    *,
    cwd: Path | None = None,
) -> list[str]:
    """Resolve bare commands against ``env['PATH']`` without ever picking from ``cwd``."""
    cmd = argv[0]
    if _has_path_sep(cmd):
        return argv
    if is_bare_python(cmd) and python_executable and _has_path_sep(python_executable):
        return [python_executable, *argv[1:]]
    resolved = _which_outside_cwd(cmd, env, cwd)
    return [resolved, *argv[1:]] if resolved else argv


def _clean_relative_cwd(raw: str) -> str:
    cleaned = raw.strip()
    if ntpath.splitdrive(cleaned)[0] or cleaned.startswith(("/", "\\")) or ":" in cleaned:
        raise ValueError("Command cwd must be relative to the repository root")
    norm = cleaned.replace("\\", "/").removeprefix("./").rstrip("/")
    if not norm or norm == "." or ".." in norm.split("/"):
        raise ValueError("Command cwd must stay inside the repository root")
    return norm


def resolve_command_cwd(root: Path, spec: Any) -> Path:
    """Resolve and validate optional relative ``spec.cwd`` within ``root``."""
    if not root.is_dir():
        raise FileNotFoundError(str(root))
    raw = getattr(spec, "cwd", None)
    if raw is None:
        return root
    norm = _clean_relative_cwd(raw)
    root_resolved = root.resolve()
    target = (root_resolved / norm).resolve()
    if not target.is_relative_to(root_resolved):
        raise ValueError("Command cwd escapes the repository root")
    if not target.is_dir():
        raise FileNotFoundError(str(target))
    return target


def prepare_spawn(
    root: Path,
    spec: Any,
    env: Mapping[str, str],
    python_executable: str | None,
) -> tuple[list[str], Path]:
    """Validate cwd and resolve command executable outside that cwd."""
    cwd = resolve_command_cwd(root, spec)
    return resolve_spawn_argv(list(spec.argv), env, python_executable, cwd=cwd), cwd
