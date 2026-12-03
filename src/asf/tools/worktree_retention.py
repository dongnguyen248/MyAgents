"""Shared run branch naming and worktree branch helpers."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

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


def _run_git_rc(worktree: Path, *args: str) -> int:
    git = shutil.which("git") or "git"
    proc = subprocess.run(  # noqa: S603
        [git, "-C", str(worktree), *args],
        capture_output=True,
        check=False,
    )
    return proc.returncode


def stage_changeset_paths(worktree: Path, paths: Sequence[str]) -> list[str]:
    """Stage only valid, non-ignored ChangeSet paths; return excluded paths."""
    root = worktree.resolve()
    excluded: list[str] = []
    for raw in paths:
        rel = raw.replace("\\", "/").lstrip("/")
        candidate = (root / rel).resolve()
        if not rel or not candidate.is_relative_to(root):
            excluded.append(raw)
            continue
        if _run_git_rc(worktree, "check-ignore", "-q", "--", rel) == 0:
            excluded.append(rel)
            continue
        if (
            candidate.exists()
            or _run_git_rc(worktree, "ls-files", "--error-unmatch", "--", rel) == 0
        ):
            _run_git_rc(worktree, "add", "--", rel)
    return excluded


_TERMINAL_STAGES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


@dataclass(frozen=True)
class RetentionPolicy:
    """Configuration for expired worktree/branch sweeps."""

    now: datetime | None = None
    retention_days_of: Callable[[str], int] | None = None


def is_retention_protected(execution: Any) -> bool:
    """True when a run's worktree/branch must never be pruned."""
    stage = execution.state.stage
    if stage == "CI_ESCALATED" or stage not in _TERMINAL_STAGES:
        return True
    cr = getattr(execution, "change_request", None)
    return isinstance(cr, dict) and cr.get("state") == "open"


def _is_expired(execution: Any, now: datetime, retention_days: int) -> bool:
    if is_retention_protected(execution):
        return False
    finished = getattr(execution, "finished_at", None) or execution.updated_at
    return (now - finished) >= timedelta(days=retention_days)


def _candidate_run_dirs(base: Path) -> list[Path]:
    return [p for p in sorted(base.iterdir()) if p.is_dir() and _RUN_ID_RE.match(p.name)]


def _sweep_project(
    workspace: Any,
    project_entry: tuple[str, Path],
    execution_of: Callable[[str], Any],
    cfg: RetentionPolicy,
) -> list[str]:
    from asf.tools.worktree import is_git_repo

    project_id, project_root = project_entry
    base = workspace._root / project_id
    if not base.is_dir() or not is_git_repo(project_root):
        return []
    now = cfg.now or datetime.now(UTC)
    days = cfg.retention_days_of(project_id) if cfg.retention_days_of else 7
    removed: list[str] = []
    for child in _candidate_run_dirs(base):
        execution = execution_of(child.name)
        if (
            execution is not None
            and _is_expired(execution, now, days)
            and workspace.remove(project_root, project_id, child.name)
        ):
            removed.append(f"{project_id}/{child.name}")
    return removed


def sweep_expired(
    workspace: Any,
    projects: Mapping[str, Path],
    execution_of: Callable[[str], Any],
    policy: RetentionPolicy | None = None,
) -> list[str]:
    """Remove worktrees and branches whose retention window has expired."""
    cfg = policy or RetentionPolicy()
    removed: list[str] = []
    for entry in projects.items():
        removed.extend(_sweep_project(workspace, entry, execution_of, cfg))
    return removed


def commit_changeset_paths(worktree: Path, message: str, paths: Sequence[str]) -> list[str]:
    """Stage only non-ignored ChangeSet paths, commit if staged, and return excluded."""
    excluded = stage_changeset_paths(worktree, paths)
    git = shutil.which("git") or "git"
    staged = subprocess.run(  # noqa: S603
        [git, "-C", str(worktree), "diff", "--cached", "--name-only"],
        capture_output=True,
        text=True,
        check=False,
    )
    if staged.stdout.strip():
        _run_git_rc(
            worktree,
            "-c",
            "user.name=AI Software Agents",
            "-c",
            "user.email=asf@localhost",
            "commit",
            "-m",
            message,
        )
    return excluded
