"""Repository source-root checks for TASK expectedFiles."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any

from asf.agents._shared.code_agents import task_items_from_content
from asf.agents.artifact_review.prompts import Finding
from asf.contracts.models import Artifact

_MIN_SRC_PARTS = 2


def extract_source_roots(file_paths: Iterable[str]) -> frozenset[str]:
    """Derive known code/test source roots from repository file paths."""
    roots: set[str] = set()
    for raw in file_paths:
        norm = raw.replace("\\", "/").lstrip("./")
        parts = [p for p in norm.split("/") if p]
        if len(parts) < _MIN_SRC_PARTS:
            continue
        if "src" in parts:
            idx = parts.index("src")
            if idx == 0 and len(parts) > _MIN_SRC_PARTS:
                roots.add(f"{parts[0]}/{parts[1]}")
            else:
                roots.add("/".join(parts[: idx + 1]))
        else:
            roots.add(parts[0])
    return frozenset(roots)


def _matches_known_root(path: str, known_roots: Collection[str]) -> bool:
    norm = path.replace("\\", "/").lstrip("./")
    if "/" not in norm:
        return True
    return any(norm == root or norm.startswith(f"{root}/") for root in known_roots)


def _root_finding(
    idx: int,
    task_id: str,
    path: str,
    known_roots: Collection[str],
) -> Finding:
    return Finding(
        id=f"MECH-PATH-{idx}",
        severity="MAJOR",
        category="COMPLETENESS",
        location=task_id,
        problem=(
            f"Target path '{path}' is outside known repository source roots "
            f"({', '.join(sorted(known_roots))})."
        ),
        required_change=f"Move '{path}' under an existing source root.",
        source="mechanical",
    )


def _task_expected_files(item: dict[str, Any]) -> list[str]:
    files = item.get("expectedFiles")
    if not isinstance(files, list):
        return []
    return [p for p in files if isinstance(p, str)]


def check_task_target_roots(
    artifact: Artifact,
    known_roots: Collection[str] | None,
) -> list[Finding]:
    """Flag TASK expectedFiles outside known repository source roots as MAJOR."""
    if not known_roots:
        return []
    try:
        items = task_items_from_content(artifact.content)
    except ValueError:
        return []
    findings: list[Finding] = []
    for item in items:
        task_id = str(item.get("id") or "tasks")
        for path in _task_expected_files(item):
            if not _matches_known_root(path, known_roots):
                findings.append(_root_finding(len(findings) + 1, task_id, path, known_roots))
    return findings
