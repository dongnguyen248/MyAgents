"""Shared run branch naming and worktree branch helpers."""

from __future__ import annotations

import re
from pathlib import Path

_MAX_BRANCH_LEN = 120
_NON_SLUG = re.compile(r"[^a-z0-9-]+")
_MULTI_DASH = re.compile(r"-{2,}")


def _slug(value: str, fallback: str) -> str:
    cleaned = _NON_SLUG.sub("-", value.lower())
    cleaned = _MULTI_DASH.sub("-", cleaned).strip("-")
    return cleaned or fallback


def branch_for_run(task_id: str, run_id: str) -> str:
    """Return deterministic ``asf/<task-slug>-<run-id>`` capped at 120 chars."""
    run_slug = _slug(run_id, "run")
    prefix = "asf/"
    suffix = f"-{run_slug}"
    budget = _MAX_BRANCH_LEN - len(prefix) - len(suffix)
    task_slug = _slug(task_id, "task")
    if budget <= 0:
        return f"{prefix}{run_slug}"[:_MAX_BRANCH_LEN]
    if len(task_slug) > budget:
        task_slug = task_slug[:budget].rstrip("-") or "task"
    return f"{prefix}{task_slug}{suffix}"


def _head_file(worktree_path: Path) -> Path | None:
    dot_git = worktree_path / ".git"
    if dot_git.is_dir():
        return dot_git / "HEAD"
    if dot_git.is_file():
        line = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        if line.startswith("gitdir:"):
            target = Path(line[len("gitdir:") :].strip())
            if not target.is_absolute():
                target = (worktree_path / target).resolve()
            return target / "HEAD"
    return None


def worktree_branch_name(worktree_path: Path, run_id: str) -> str:
    """Read the checked-out branch of ``worktree_path`` or fall back to legacy."""
    head_path = _head_file(worktree_path)
    if head_path is not None and head_path.is_file():
        head = head_path.read_text(encoding="utf-8", errors="replace").strip()
        prefix = "ref: refs/heads/"
        if head.startswith(prefix):
            branch = head[len(prefix) :].strip()
            if branch:
                return branch
    return f"asf/{run_id}"
