"""Mechanical checks for TASK-stage breakdown artifacts."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from asf.agents._shared.code_agents import task_items_from_content
from asf.agents.artifact_review.collector import (
    Collector,
    Issue,
    markdown_text,
    requirement_ids,
)
from asf.contracts.models import Artifact

DEFAULT_MAX_TASKS = 50
# Cycle detection recurses once per task in the longest dependency
# chain; beyond this many tasks the cap finding already fired and the
# graph check is skipped rather than risking the recursion limit.
MAX_CYCLE_TASKS = 200

DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")


def check_task(
    collector: Collector,
    artifact: Artifact,
    upstream: Mapping[str, Artifact],
    max_tasks: int,
) -> None:
    items = _parse_items(collector, artifact)
    if items is None:
        return
    if len(items) > max_tasks:
        collector.add(
            Issue(
                "BLOCKER",
                "SCOPE",
                "artifact",
                f"The breakdown has {len(items)} tasks, over the cap of {max_tasks}.",
                f"Merge related work so the breakdown has at most {max_tasks} tasks.",
                "too-many-tasks",
                ("artifact",),
            )
        )
    ids = _check_task_items(collector, items)
    _check_task_graph(collector, items, ids)
    _check_task_coverage(collector, items, upstream)
    _check_task_tests(collector, items)
    _check_task_paths(collector, items)


def _parse_items(collector: Collector, artifact: Artifact) -> list[dict[str, Any]] | None:
    try:
        items = task_items_from_content(artifact.content)
    except ValueError:
        collector.add(
            Issue(
                "BLOCKER",
                "CORRECTNESS",
                "artifact",
                "The TASK content is not a valid task breakdown.",
                "Return the breakdown as a JSON object with a 'tasks' list.",
                "invalid-breakdown",
                ("artifact",),
            )
        )
        return None
    if not items:
        collector.add(
            Issue(
                "BLOCKER",
                "COMPLETENESS",
                "artifact",
                "The task breakdown contains no tasks.",
                "Break the plan down into at least one task.",
                "no-tasks",
                ("artifact",),
            )
        )
        return None
    return items


def _blank(value: Any) -> bool:
    return not isinstance(value, str) or not value.strip()


def _task_label(item: dict[str, Any], index: int) -> str:
    task_id = item.get("id")
    if isinstance(task_id, str) and task_id.strip():
        return task_id
    return f"tasks[{index}]"


def _check_one_item(collector: Collector, item: dict[str, Any], index: int) -> str | None:
    task_id = item.get("id")
    location = _task_label(item, index)
    for field_name in ("id", "title", "description"):
        if _blank(item.get(field_name)):
            collector.add(
                Issue(
                    "BLOCKER",
                    "COMPLETENESS",
                    location,
                    f"Task {location} has no usable '{field_name}'.",
                    f"Give task {location} a non-empty '{field_name}'.",
                    "task-missing-field",
                    (location, field_name),
                )
            )
    _check_item_criteria(collector, item, location)
    return task_id if isinstance(task_id, str) and task_id.strip() else None


def _check_item_criteria(collector: Collector, item: dict[str, Any], location: str) -> None:
    criteria = item.get("acceptanceCriteria")
    if not isinstance(criteria, list) or not criteria or any(_blank(c) for c in criteria):
        collector.add(
            Issue(
                "BLOCKER",
                "COMPLETENESS",
                location,
                f"Task {location} has no usable acceptance criteria.",
                f"Give task {location} at least one concrete acceptance criterion.",
                "task-no-ac",
                (location,),
            )
        )


def _check_task_items(collector: Collector, items: list[dict[str, Any]]) -> list[str]:
    ids: list[str] = []
    for index, item in enumerate(items):
        task_id = _check_one_item(collector, item, index)
        if task_id is not None:
            ids.append(task_id)
    for duplicate in sorted({item for item in ids if ids.count(item) > 1}):
        collector.add(
            Issue(
                "BLOCKER",
                "CONSISTENCY",
                duplicate,
                f"Task id {duplicate} is used more than once.",
                f"Give every task a unique id; {duplicate} must appear once.",
                "dup-task",
                (duplicate,),
            )
        )
    return ids


def _task_deps(item: dict[str, Any]) -> list[str]:
    deps = item.get("dependsOn")
    if not isinstance(deps, list):
        return []
    return [dep for dep in deps if isinstance(dep, str)]


def _check_task_graph(collector: Collector, items: list[dict[str, Any]], ids: list[str]) -> None:
    known = set(ids)
    deps: dict[str, list[str]] = {}
    for item in items:
        task_id = item.get("id")
        if not isinstance(task_id, str) or task_id not in known:
            continue
        task_deps = _task_deps(item)
        deps[task_id] = [dep for dep in task_deps if dep in known]
        _check_dep_targets(collector, task_id, task_deps, known)
    if len(ids) <= MAX_CYCLE_TASKS:
        cycle = _find_cycle(ids, deps)
        if cycle is not None:
            collector.add(
                Issue(
                    "BLOCKER",
                    "CONSISTENCY",
                    cycle[0],
                    f"Task dependencies contain a cycle: {' -> '.join(cycle)}.",
                    "Break the dependency cycle so the tasks form a DAG.",
                    "dep-cycle",
                    tuple(sorted(set(cycle))),
                )
            )


def _check_dep_targets(
    collector: Collector, task_id: str, task_deps: list[str], known: set[str]
) -> None:
    for dep in task_deps:
        if dep == task_id:
            collector.add(
                Issue(
                    "BLOCKER",
                    "CONSISTENCY",
                    task_id,
                    f"Task {task_id} depends on itself.",
                    f"Remove the self-dependency from task {task_id}.",
                    "self-dep",
                    (task_id,),
                )
            )
        elif dep not in known:
            collector.add(
                Issue(
                    "BLOCKER",
                    "CONSISTENCY",
                    task_id,
                    f"Task {task_id} depends on unknown task {dep}.",
                    f"Point the dependency of {task_id} at an existing task or remove it.",
                    "unknown-dep",
                    (task_id, dep),
                )
            )


def _find_cycle(ids: list[str], deps: dict[str, list[str]]) -> list[str] | None:
    color = dict.fromkeys(ids, 0)
    for start in ids:
        if color[start] == 0:
            cycle = _visit(start, deps, color, [start])
            if cycle is not None:
                return cycle
    return None


def _visit(
    node: str, deps: dict[str, list[str]], color: dict[str, int], path: list[str]
) -> list[str] | None:
    color[node] = 1
    for nxt in deps.get(node, []):
        if color.get(nxt) == 1:
            return path[path.index(nxt) :] + [nxt]
        if color.get(nxt) == 0:
            path.append(nxt)
            cycle = _visit(nxt, deps, color, path)
            if cycle is not None:
                return cycle
            path.pop()
    color[node] = 2
    return None


def _task_haystack(item: dict[str, Any]) -> str:
    parts = [item.get("title"), item.get("description"), item.get("verificationHint")]
    criteria = item.get("acceptanceCriteria")
    if isinstance(criteria, list):
        parts.extend(c for c in criteria if isinstance(c, str))
    return " ".join(part for part in parts if isinstance(part, str))


def _check_task_coverage(
    collector: Collector, items: list[dict[str, Any]], upstream: Mapping[str, Artifact]
) -> None:
    spec = upstream.get("SPEC")
    if spec is None:
        return
    haystack = "\n".join(_task_haystack(item) for item in items)
    for req_id in requirement_ids(markdown_text(spec)):
        if req_id not in haystack:
            collector.add(
                Issue(
                    "BLOCKER",
                    "TRACEABILITY",
                    req_id,
                    f"SPEC requirement {req_id} is covered by no task.",
                    f"Add or extend a task so it explicitly covers {req_id}.",
                    "uncovered-req",
                    (req_id,),
                )
            )


def _check_task_tests(collector: Collector, items: list[dict[str, Any]]) -> None:
    for item in items:
        task_id = item.get("id")
        if not isinstance(task_id, str) or not task_id.strip():
            continue
        if "test" not in _task_haystack(item).lower():
            collector.add(
                Issue(
                    "MINOR",
                    "TESTABILITY",
                    task_id,
                    f"Task {task_id} never mentions how it will be tested.",
                    f"State the test or check that proves task {task_id} is done.",
                    "task-no-test",
                    (task_id,),
                )
            )


def _check_task_paths(collector: Collector, items: list[dict[str, Any]]) -> None:
    for index, item in enumerate(items):
        location = _task_label(item, index)
        files = item.get("expectedFiles")
        if not isinstance(files, list):
            continue
        for path in files:
            if isinstance(path, str) and _unsafe_path(path):
                collector.add(
                    Issue(
                        "BLOCKER",
                        "RISK",
                        location,
                        f"Expected file '{path}' is not a safe relative project path.",
                        f"Change '{path}' to a relative path inside the project.",
                        "unsafe-path",
                        (location, path),
                    )
                )


def _unsafe_path(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    return path.startswith("/") or bool(DRIVE_PATTERN.match(path)) or ".." in parts
