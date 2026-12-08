from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def _reject_home_dir(resolved: Path, raw: str) -> None:
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        return
    if resolved == home:
        raise ValueError(f"repository.path must not be the user home directory: {raw!r}")


def validate_repository_path(repository: Mapping[str, Any]) -> None:
    """Validate optional repository.path when registering or updating a project."""
    raw = repository.get("path")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return
    if not isinstance(raw, str):
        raise ValueError("repository.path must be a string")
    try:
        resolved = Path(raw.strip()).resolve()
    except OSError:
        raise ValueError(f"repository.path is invalid: {raw!r}") from None
    if not resolved.exists():
        raise ValueError(f"repository.path does not exist: {raw!r}")
    if not resolved.is_dir():
        raise ValueError(f"repository.path must be a directory: {raw!r}")
    if resolved == Path(resolved.anchor):
        raise ValueError(f"repository.path must not be a filesystem root: {raw!r}")
    _reject_home_dir(resolved, raw)
    try:
        with os.scandir(resolved):
            pass
    except OSError:
        raise ValueError(f"repository.path is not readable: {raw!r}") from None
