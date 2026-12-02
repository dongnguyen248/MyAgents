"""Trusted operator Python-interpreter resolution for LocalSandbox."""

from __future__ import annotations

import os
import posixpath
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path

_MODE_INHERIT = "inherit"
_MODE_BACKEND = "backend"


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


def _validate_interpreter_path(raw: str, project_id: str) -> str:
    if raw.startswith(("\\\\", "//")):
        raise ValueError(
            f"Project {project_id}: configuration.sandboxPython {raw!r} must not be a UNC path",
        )
    candidate = Path(raw)
    if candidate.is_symlink():
        raise ValueError(
            f"Project {project_id}: configuration.sandboxPython {raw!r} must not be a symlink",
        )
    if not candidate.is_absolute() or not candidate.is_file():
        raise ValueError(
            f"Project {project_id}: configuration.sandboxPython {raw!r} "
            "must be an existing absolute interpreter path",
        )
    if os.name != "nt" and not os.access(candidate, os.X_OK):
        raise ValueError(
            f"Project {project_id}: configuration.sandboxPython {raw!r} must be executable",
        )
    return str(candidate)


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
