"""Repository listing support for the Task agent.

The breakdown is written against a bounded tree listing of the run's
repository (built by the shared repo-map tree builder). The listing
also grounds an advisory check: an expectedFile that is absent from
the listing is usually a new file to create, but one whose basename
matches a listed file looks like a wrong folder or wrong case for
existing code — worth a warning, never an error.
"""

from __future__ import annotations

import logging

from asf.agents._shared.repomap import TreeListing, build_tree_listing
from asf.agents.task.items import TaskItem
from asf.tools.ports import RepositoryPort

logger = logging.getLogger(__name__)

__all__ = [
    "expected_file_warnings",
    "log_expected_file_warnings",
    "repository_listing",
    "resolve_expected_files",
]


def _unique_basename_map(paths: tuple[str, ...]) -> dict[str, str]:
    grouped: dict[str, list[str]] = {}
    for listed_path in paths:
        grouped.setdefault(listed_path.rsplit("/", 1)[-1].lower(), []).append(listed_path)
    return {name: matches[0] for name, matches in grouped.items() if len(matches) == 1}


def repository_listing(repository: RepositoryPort | None) -> TreeListing | None:
    """The run repository's tree listing, or None when there is none."""
    if repository is None:
        return None
    listing = build_tree_listing(repository, ref="HEAD")
    return listing if listing.paths else None


def _resolve_task_files(
    task: TaskItem,
    listed: set[str],
    unique_by_name: dict[str, str],
) -> tuple[TaskItem, list[dict[str, str]]]:
    updated: list[str] = []
    warnings: list[dict[str, str]] = []
    for path in task.expected_files:
        if path in listed:
            if path not in updated:
                updated.append(path)
            continue
        twin = unique_by_name.get(path.rsplit("/", 1)[-1].lower())
        resolved = twin if twin is not None else path
        if twin is not None:
            warnings.append({"task": task.id, "path": path, "similarTo": twin})
        if resolved not in updated:
            updated.append(resolved)
    return task.model_copy(update={"expected_files": updated}), warnings


def resolve_expected_files(
    tasks: list[TaskItem], listing: TreeListing | None
) -> tuple[list[TaskItem], list[dict[str, str]]]:
    """Auto-resolve unique wrong-folder/case expectedFiles and return warnings."""
    if listing is None:
        return tasks, []
    listed = set(listing.paths)
    unique_by_name = _unique_basename_map(listing.paths)
    resolved_tasks: list[TaskItem] = []
    warnings: list[dict[str, str]] = []
    for task in tasks:
        resolved_task, task_warnings = _resolve_task_files(task, listed, unique_by_name)
        resolved_tasks.append(resolved_task)
        warnings.extend(task_warnings)
    return resolved_tasks, warnings


def expected_file_warnings(
    tasks: list[TaskItem], listing: TreeListing | None
) -> list[dict[str, str]]:
    """Flags expectedFiles that look like mis-named existing code."""
    if listing is None:
        return []
    listed = set(listing.paths)
    by_basename: dict[str, str] = {}
    for listed_path in listing.paths:
        by_basename.setdefault(listed_path.rsplit("/", 1)[-1].lower(), listed_path)
    warnings: list[dict[str, str]] = []
    for task in tasks:
        for path in task.expected_files:
            if path in listed:
                continue
            twin = by_basename.get(path.rsplit("/", 1)[-1].lower())
            if twin is not None:
                warnings.append({"task": task.id, "path": path, "similarTo": twin})
    return warnings


def log_expected_file_warnings(warnings: list[dict[str, str]]) -> None:
    for warning in warnings:
        logger.warning(
            "Task %s: expectedFile '%s' is not in the repository listing; "
            "a file with that name exists at '%s'",
            warning["task"],
            warning["path"],
            warning["similarTo"],
        )
