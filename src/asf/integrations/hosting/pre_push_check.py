"""Pre-push file filtering, secret scanning, and size/count guards."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from asf.agents._shared.security import scan_secrets
from asf.tools.changeset import ChangeSet, FileChange

_MAX_FILE_BYTES = 1024 * 1024
_MAX_PUSH_FILES = 200
_ALLOWED_ENV_NAMES = frozenset({".env.example", ".env.sample"})


def _is_disallowed_env_file(rel_path: str) -> bool:
    name = Path(rel_path).name.lower()
    if not name.startswith(".env"):
        return False
    return name not in _ALLOWED_ENV_NAMES


def _check_text_payload(rel_path: str, raw: bytes) -> list[str]:
    if _is_disallowed_env_file(rel_path):
        return [f"Disallowed environment file in push: {rel_path}"]
    if b"\x00" in raw:
        return [f"Binary file blocked from push: {rel_path}"]
    if len(raw) > _MAX_FILE_BYTES:
        return [f"File exceeds 1 MB limit ({len(raw)} bytes): {rel_path}"]
    text = raw.decode("utf-8", errors="replace")
    matches = scan_secrets(text, file_path=rel_path)
    return [f"Potential secret ({m.pattern_name}) detected in {rel_path}" for m in matches]


def _check_file_change(change: FileChange) -> list[str]:
    if change.operation == "delete":
        return []
    raw = (change.content or "").encode("utf-8")
    return _check_text_payload(change.path, raw)


def validate_changesets_for_push(changesets: Sequence[ChangeSet]) -> list[str]:
    """Validate all checkpoint ChangeSets before pushing."""
    errors: list[str] = []
    seen_paths: set[str] = set()
    for cs in changesets:
        for change in cs.changes:
            seen_paths.add(change.path)
            errors.extend(_check_file_change(change))
    if len(seen_paths) > _MAX_PUSH_FILES:
        errors.append(f"Push exceeds {_MAX_PUSH_FILES}-file limit ({len(seen_paths)} files)")
    return errors


def _run_git(worktree: Path, *args: str) -> subprocess.CompletedProcess[str]:
    git = shutil.which("git") or "git"
    return subprocess.run(  # noqa: S603
        [git, "-C", str(worktree), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _worktree_changed_paths(worktree: Path, base_branch: str) -> list[str]:
    proc = _run_git(worktree, "diff", "--name-only", f"{base_branch}...HEAD")
    if proc.returncode != 0:
        proc = _run_git(worktree, "ls-files")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def validate_worktree_for_push(worktree: Path, base_branch: str) -> list[str]:
    """Validate committed worktree changes against base_branch before pushing."""
    paths = _worktree_changed_paths(worktree, base_branch)
    errors: list[str] = []
    if len(paths) > _MAX_PUSH_FILES:
        errors.append(f"Push exceeds {_MAX_PUSH_FILES}-file limit ({len(paths)} files)")
    root = worktree.resolve()
    for rel in paths:
        candidate = (root / rel).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            continue
        errors.extend(_check_text_payload(rel, candidate.read_bytes()))
    return errors
