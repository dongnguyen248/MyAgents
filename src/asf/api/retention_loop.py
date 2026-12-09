"""Periodic 1-hour worktree/branch retention sweep for the API process."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from asf.configuration.project import branch_retention_days_of
from asf.tools.worktree_retention import RetentionPolicy, sweep_expired

logger = logging.getLogger(__name__)

RETENTION_SWEEP_INTERVAL_SECONDS = 3600


def run_retention_sweep_once(
    workspace: Any,
    projects: Mapping[str, Path],
    execution_of: Callable[[str], Any],
    now: datetime | None = None,
) -> list[str]:
    """Run one retention sweep pass across all configured git projects."""
    policy = RetentionPolicy(now=now)
    removed = sweep_expired(workspace, projects, execution_of, policy)
    if removed:
        logger.info("Retention sweep removed %d expired worktree(s)", len(removed))
    return removed


def start_retention_loop(
    workspace: Any,
    projects_of: Callable[[], tuple[Mapping[str, Path], Callable[[str], int]]],
    execution_of: Callable[[str], Any],
    interval_seconds: int = RETENTION_SWEEP_INTERVAL_SECONDS,
) -> threading.Event:
    """Start a daemon thread running retention sweeps every ``interval_seconds``."""
    stop = threading.Event()

    def _loop() -> None:
        while not stop.wait(interval_seconds):
            try:
                projects, days_of = projects_of()
                sweep_expired(
                    workspace,
                    projects,
                    execution_of,
                    RetentionPolicy(retention_days_of=days_of),
                )
            except Exception:
                logger.exception("Periodic worktree retention sweep failed")

    thread = threading.Thread(target=_loop, name="worktree-retention-sweep", daemon=True)
    thread.start()
    return stop


def project_retention_map(profiles: Any) -> tuple[dict[str, Path], Callable[[str], int]]:
    """Build (project_roots, retention_days_fn) from a project profile store."""
    roots: dict[str, Path] = {}
    days: dict[str, int] = {}
    ids = profiles.list_ids() if hasattr(profiles, "list_ids") else profiles.keys()
    for pid in ids:
        profile = profiles.get(pid)
        if not profile:
            continue
        repo = profile.get("repository") or {}
        path_str = repo.get("path")
        if isinstance(path_str, str) and path_str.strip():
            roots[pid] = Path(path_str)
            days[pid] = branch_retention_days_of(repo)
    return roots, lambda pid: days.get(pid, 7)


def start_service_retention_loop(worktrees: Any, service: Any, store: Any) -> threading.Event:
    """Wire and start the 1-hour retention sweep for the API service."""
    return start_retention_loop(
        worktrees,
        lambda: project_retention_map(service._project_profiles),
        store.get_execution,
    )
