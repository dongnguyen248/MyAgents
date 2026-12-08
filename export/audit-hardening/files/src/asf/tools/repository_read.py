"""Guarded reads of a project folder (F-12).

``LocalRepository`` feeds the code agents' prompts from the project folder, so a
read has to obey the same rules as a change set: the always-denied list still
applies (``.env*``, ``*.pem``, ``*.key``, ``.git/``, lock files — whatever the
agents read travels to the model provider), and a symlink is never followed,
because a link inside the project can point at a key file outside it or at the
project's own ``.env``.

The refusal is a typed :class:`~asf.tools.ports.DeniedPathError` (or another
:class:`~asf.tools.ports.RepositoryError`) carrying only the reason — never any
file content, which would undo the point of refusing the read.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from asf.agents._shared.paths import check_denied_paths
from asf.tools._safe_open import read_contained_nofollow_bytes
from asf.tools.changeset_apply import resolve_within
from asf.tools.ports import (
    DeniedPathError,
    FileNotFoundInRepository,
    FileTooLargeError,
    RepositoryError,
    safe_path_label,
)

__all__ = ["denied_reason", "ensure_allowed", "is_listable", "read_text"]


def denied_reason(path: str) -> str | None:
    """Why ``path`` must not be read at all, or ``None`` when it is allowed."""
    issues = check_denied_paths(path)
    return issues[0] if issues else None


def ensure_allowed(path: str, ref: str) -> None:
    """Raise :class:`DeniedPathError` when ``path`` is on the always-denied list."""
    denial = denied_reason(path)
    if denial is not None:
        raise DeniedPathError(path, ref, denial)


def is_listable(entry: Path, relative: str) -> bool:
    """Whether ``relative`` may appear in the tree the agents are shown."""
    if entry.is_symlink():
        return False
    return denied_reason(relative) is None


def read_text(root: Path, path: str, ref: str, max_bytes: int) -> str:
    """Read ``path`` under ``root`` without following links or reading secrets."""
    ensure_allowed(path, ref)
    data = read_contained_nofollow_bytes(root, path, max_bytes)
    if data is None:
        raise _read_failure(root, path, ref, max_bytes)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise RepositoryError(
            f"Invalid UTF-8: {safe_path_label(path)}", path=path, ref=ref
        ) from None


def _read_failure(root: Path, path: str, ref: str, max_bytes: int) -> RepositoryError:
    """The precise reason the no-follow reader refused this path."""
    resolve_within(root, path)
    target = root.resolve() / Path(*PurePosixPath(path).parts)
    if target.is_symlink():
        return RepositoryError(
            f"File '{safe_path_label(path)}' is a symbolic link; refusing to follow it",
            path=path,
            ref=ref,
        )
    if not target.exists():
        return FileNotFoundInRepository(path, ref)
    if target.stat().st_size > max_bytes:
        return FileTooLargeError(path, ref, max_bytes=max_bytes)
    return RepositoryError(f"File '{safe_path_label(path)}' cannot be read", path=path, ref=ref)
