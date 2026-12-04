"""Applying a change set to a real folder, shared by the local sandboxes."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from time import perf_counter
from typing import Literal

from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.changeset_observer import ChangeObserver, FileApplication, FileOutcome
from asf.tools.ports import (
    AppliedRelabel,
    FileObservation,
    FileTiming,
    RepositoryError,
    SandboxApplyError,
    SandboxFailure,
    safe_path_label,
)

logger = logging.getLogger(__name__)

__all__ = ["apply_changeset", "resolve_within"]


def resolve_within(root: Path, path: str) -> Path:
    """Resolve a repository-relative path, refusing anything outside root."""
    if (
        not path
        or PurePosixPath(path).is_absolute()
        or PureWindowsPath(path).is_absolute()
        or PureWindowsPath(path).drive
    ):
        raise RepositoryError(f"Path must be relative: {safe_path_label(path)!r}", path=path)
    resolved_root = root.resolve()
    candidate = (resolved_root / Path(*PurePosixPath(path).parts)).resolve()
    if not candidate.is_relative_to(resolved_root):
        raise RepositoryError(
            f"Path escapes the project folder: {safe_path_label(path)!r}", path=path
        )
    return candidate


def _apply_failure(root: Path) -> SandboxFailure:
    return SandboxFailure("start", "SandboxApplyError", cwd=root)


def _operation_for_missing(
    change: FileChange,
    relabels: list[AppliedRelabel],
    *,
    allow_relabel: bool,
    root: Path,
) -> Literal["create"]:
    if allow_relabel and change.operation == "modify" and change.content is not None:
        relabels.append(AppliedRelabel(change.path, "modify", "create"))
        logger.warning(
            "changeset relabel: %s labelled modify but absent from the "
            "working tree; applying as create (full content supplied)",
            safe_path_label(change.path),
        )
        return "create"
    if change.operation == "modify":
        raise SandboxApplyError(
            f"apply failed: cannot modify missing file {safe_path_label(change.path)}",
            command=None,
            failure=_apply_failure(root),
        )
    raise SandboxApplyError(
        f"Cannot {change.operation} missing file: {safe_path_label(change.path)}",
        command=None,
        failure=_apply_failure(root),
    )


def _planned_targets(
    root: Path, changes: ChangeSet, allow_relabel: bool, observer: ChangeObserver | None
) -> tuple[list[FileApplication], list[AppliedRelabel]]:
    targets: list[FileApplication] = []
    relabels: list[AppliedRelabel] = []
    for change in changes.changes:
        try:
            targets.append(_plan_target(root, change, allow_relabel, relabels))
        except Exception as error:
            _reject_observer(observer, change, error)
            raise
    return targets, relabels


def _plan_target(
    root: Path, change: FileChange, allow_relabel: bool, relabels: list[AppliedRelabel]
) -> FileApplication:
    try:
        target = resolve_within(root, change.path)
    except RepositoryError as error:
        raise SandboxApplyError(str(error), command=None, failure=_apply_failure(root)) from None
    exists = target.is_file()
    if change.operation == "create" and exists:
        raise SandboxApplyError(
            f"Cannot create existing file: {safe_path_label(change.path)}",
            command=None,
            failure=_apply_failure(root),
        )
    operation = change.operation
    if operation in ("modify", "delete") and not exists:
        operation = _operation_for_missing(change, relabels, allow_relabel=allow_relabel, root=root)
    return FileApplication(change.path, target, operation, change.content)


def _reject_observer(observer: ChangeObserver | None, change: FileChange, error: Exception) -> None:
    if observer is None:
        return
    try:
        observer.reject(change, type(error).__name__)
    except Exception:
        logger.debug("Map file observer unavailable", exc_info=False)


def apply_changeset(
    root: Path,
    changes: ChangeSet,
    allow_relabel: bool,
    on_file: Callable[[FileObservation], None] | None = None,
) -> tuple[AppliedRelabel, ...]:
    """Write a change set into root, validating the whole set first.

    A bad change set leaves the folder untouched. With
    ``allow_relabel`` — only for a managed worktree that was just reset
    to HEAD, which removes files an earlier change set created — a
    modify carrying the file's full content whose target is absent is
    applied as a create and reported in the returned relabels: the
    label was aligned with a tree state the reset destroyed, while the
    intent (set this path to this content) is unambiguous. Without it
    (a real project folder), a modify of a missing file is a hard
    failure naming the path, so a typo cannot silently create a file.
    A delete of a missing file always fails, naming the path.
    """
    if not root.is_dir():
        raise SandboxApplyError(
            f"apply failed: working directory does not exist: {safe_path_label(str(root))} "
            "(it may have been moved or removed; one possible cause is "
            "antivirus software)",
            command=None,
            failure=_apply_failure(root),
        )
    observer = _make_observer(on_file)
    targets, relabels = _planned_targets(root, changes, allow_relabel, observer)
    for application in targets:
        _apply_file(application, observer, root)
    return tuple(relabels)


def _make_observer(callback: Callable[[FileObservation], None] | None) -> ChangeObserver | None:
    if callback is None:
        return None
    try:
        return ChangeObserver(callback)
    except Exception:
        logger.debug("Map file observer unavailable", exc_info=False)
        return None


def _apply_file(application: FileApplication, observer: ChangeObserver | None, root: Path) -> None:
    if observer is None:
        _write_file(application, root)
        return
    at = datetime.now(UTC)
    started = perf_counter()
    preimage = _start_observer(observer, application, at)
    try:
        _write_file(application, root)
    except Exception as error:
        _end_observer(observer, application, preimage, _outcome(at, started, type(error).__name__))
        raise
    _end_observer(observer, application, preimage, _outcome(at, started, None))


def _write_file(application: FileApplication, root: Path) -> None:
    try:
        if application.operation == "delete":
            application.target.unlink()
        else:
            application.target.parent.mkdir(parents=True, exist_ok=True)
            application.target.write_bytes((application.content or "").encode("utf-8"))
    except OSError as error:
        raise SandboxApplyError(
            f"apply failed: {type(error).__name__} on {safe_path_label(application.path)}",
            command=None,
            failure=SandboxFailure(
                "apply",
                type(error).__name__,
                cwd=root,
                errno=error.errno,
            ),
        ) from None


def _outcome(at: datetime, started: float, error: str | None) -> FileOutcome:
    duration = max(0, int((perf_counter() - started) * 1000))
    return FileOutcome(error, FileTiming(at, duration))


def _start_observer(
    observer: ChangeObserver, application: FileApplication, at: datetime
) -> bytes | None:
    try:
        return observer.start(application, at)
    except Exception:
        logger.debug("Map file observer unavailable", exc_info=False)
        return None


def _end_observer(
    observer: ChangeObserver,
    application: FileApplication,
    preimage: bytes | None,
    outcome: FileOutcome,
) -> None:
    try:
        observer.end(application, preimage, outcome)
    except Exception:
        logger.debug("Map file observer unavailable", exc_info=False)
