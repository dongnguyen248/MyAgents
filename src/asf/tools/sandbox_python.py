"""Trusted operator Python-interpreter resolution for LocalSandbox."""

from __future__ import annotations

import os
import posixpath
import sys
from pathlib import Path

_MODE_INHERIT = "inherit"
_MODE_BACKEND = "backend"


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
    candidate = Path(raw)
    if not candidate.is_absolute() or not candidate.is_file():
        raise ValueError(
            f"Project {project_id}: configuration.sandboxPython {raw!r} "
            "must be an existing absolute interpreter path",
        )
    return str(candidate)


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
