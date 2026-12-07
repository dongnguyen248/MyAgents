"""Priority ranking and per-project direct-workspace exclusivity helpers for RunQueue."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from asf.common.constants.workflow import (
    DEFAULT_TASK_PRIORITY,
    DELIVERY_MODE_DIRECT_PUSH,
    PRIORITY_RANK,
)
from asf.configuration.project import workspace_mode_of

_TERMINAL_STAGES = frozenset(
    {"COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED", "CANCELLED", "BLOCKED"}
)


def priority_of_run(run: Any) -> str:
    """Return normalized task priority for a run (default MEDIUM)."""
    ctx = getattr(run, "context", None)
    raw = ctx.get("priority") if isinstance(ctx, Mapping) else None
    if isinstance(raw, str) and raw.upper() in PRIORITY_RANK:
        return raw.upper()
    return DEFAULT_TASK_PRIORITY


def priority_rank(priority: str) -> int:
    """Return integer sort rank for a priority string (lower runs first)."""
    return PRIORITY_RANK.get(priority.upper(), PRIORITY_RANK[DEFAULT_TASK_PRIORITY])


def is_exclusive_run(
    run: Any,
    project_profiles: Mapping[str, Mapping[str, Any]],
) -> bool:
    """True when the run writes directly to the project's local working tree."""
    if run is None:
        return False
    ctx = getattr(run, "context", None)
    if isinstance(ctx, Mapping) and ctx.get("deliveryMode") == DELIVERY_MODE_DIRECT_PUSH:
        return True
    project_id = getattr(run, "project_id", "")
    profile = project_profiles.get(project_id)
    repo = profile.get("repository") if isinstance(profile, Mapping) else None
    return isinstance(repo, Mapping) and workspace_mode_of(repo) == "direct"


def busy_exclusive_projects(
    runs: Iterable[Any],
    active_ids: set[str],
    queued_ids: set[str],
    project_profiles: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    """Projects currently held by a non-terminal direct/direct-push run.

    Includes actively driving runs AND parked non-terminal runs (ESCALATED,
    PAUSED, REVIEW) that still hold edits in the project's working directory,
    while excluding runs that are still queued and have not started yet.
    """
    busy: set[str] = set()
    for run in runs:
        run_id = getattr(run, "id", "")
        state = getattr(run, "state", None)
        stage = getattr(state, "stage", "")
        if stage in _TERMINAL_STAGES:
            continue
        if not is_exclusive_run(run, project_profiles):
            continue
        if run_id in active_ids or run_id not in queued_ids:
            busy.add(str(getattr(run, "project_id", "")))
    return busy
