"""Post-schema checks on a project profile: keys, rules, ``repository.path`` (A2).

A project's folder is where every run of that project writes, so the dashboard
refuses one that cannot serve as a working tree: a missing path, a file, a
relative path, the filesystem root or the user's home. Checked only when a
profile is created or updated — a project already stored keeps working, and a
folder that disappears later fails at run time with the sandbox's explicit
"working directory" error instead of blocking the dashboard.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from asf.api.project_rule_resolution import validate_project_rule_files
from asf.configuration.project import keep_changes_on_failure_of, workspace_mode_of

__all__ = ["validate_profile_extras", "validate_repository_path"]


def validate_profile_extras(service: Any, profile: Any) -> None:
    """The profile keys and folders the schema alone cannot check.

    ``repository`` is a free-form map in the profile model, so a bad value has to
    fail creation/update exactly like a schema error: a ``ValueError`` here is
    what the API turns into HTTP 422.
    """
    workspace_mode_of(profile.repository)
    keep_changes_on_failure_of(profile.repository)
    validate_project_rule_files(service, profile)
    validate_repository_path(profile.repository)


def validate_repository_path(repository: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` (HTTP 422) when ``repository['path']`` is unusable.

    A blank or absent path means "no local folder" (the in-memory repository is
    used) and stays valid. Not being a git repository is fine: direct mode
    supports plain folders.
    """
    path = repository.get("path")
    if not isinstance(path, str) or not path.strip():
        return
    _reject_unsafe_folder(_resolved_folder(path))


def _resolved_folder(path: str) -> Path:
    """The existing, readable folder ``path`` names; ``ValueError`` otherwise."""
    candidate = Path(path)
    if not candidate.is_absolute():
        raise ValueError(f"repository.path must be an absolute path: {path!r}")
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ValueError(f"repository.path does not exist: {path}") from error
    if not resolved.is_dir():
        raise ValueError(f"repository.path is not a directory: {path}")
    if not os.access(resolved, os.R_OK | os.X_OK):
        raise ValueError(f"repository.path is not readable: {path}")
    return resolved


def _reject_unsafe_folder(resolved: Path) -> None:
    """Refuses the two folders a run must never treat as a project root."""
    if resolved == Path(resolved.anchor):
        raise ValueError("repository.path must not be the filesystem root")
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):  # pragma: no cover - unusual HOME values
        return
    if resolved == home:
        raise ValueError("repository.path must not be the user's home directory")
