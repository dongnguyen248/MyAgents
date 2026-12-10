"""Composing a fix reply onto the effective state: the checks that
keep the composed replacement complete and its deletes honest."""

from __future__ import annotations

import json
from collections.abc import Collection
from fnmatch import fnmatch
from pathlib import PurePosixPath
from typing import Any

from asf.agents._shared.repair import RepairableOutputError, enrich_parse_error
from asf.agents.base import AgentErrorOptions, AgentExecutionError
from asf.contracts.models import AgentRequest
from asf.tools.changeset import ChangeSet
from asf.tools.edit_blocks import EditBlockError
from asf.tools.ports import RepositoryPort

__all__ = [
    "BaseSnapshotRepository",
    "block_parse_error",
    "check_completeness",
    "check_delete_targets",
    "check_non_noop_fix",
    "compose_replacement",
    "effective_existing",
    "fix_metadata",
    "fix_no_progress_error",
    "replaceable_paths",
    "resolve_base_provenance",
]


def fix_no_progress_error() -> AgentExecutionError:
    """Build the non-retryable escalation error for no-op fix replies."""
    return AgentExecutionError(
        "LLM_INVALID_RESPONSE",
        "Fix không đề xuất thay đổi; xem TEST_REPORT",
        AgentErrorOptions(
            category="LLM",
            retryable=False,
            details={"reason": "FIX_NO_PROGRESS"},
        ),
    )


def block_parse_error(error: EditBlockError, reply: str, finish_reason: str | None) -> Exception:
    """Convert an EditBlockError into either FIX_NO_PROGRESS or a repairable error."""
    if error.details.get("reason") == "noop-create":
        return fix_no_progress_error()
    return RepairableOutputError(
        error.safe_message,
        model_message=enrich_parse_error(
            str(error), path=error.path, existing_content=error.existing_content
        ),
        details={
            **error.details,
            "cause": error.safe_message,
            "replyChars": len(reply),
            "finishReason": finish_reason,
        },
    )


def check_non_noop_fix(previous: ChangeSet, replacement: ChangeSet) -> None:
    """Reject a fix replacement that leaves the changeset identical to the previous one."""
    prev_map = {c.path: (c.operation, c.content) for c in previous.changes}
    next_map = {c.path: (c.operation, c.content) for c in replacement.changes}
    if prev_map == next_map:
        raise fix_no_progress_error()


def effective_existing(existing: dict[str, str], previous_changeset: ChangeSet) -> dict[str, str]:
    # Edit blocks are written against the state the model is
    # revising: the base files with the previous changeset applied.
    # Untouched previous changes carry over into the replacement.
    effective = dict(existing)
    for change in previous_changeset.changes:
        if change.operation == "delete":
            effective.pop(change.path, None)
        elif change.content is not None:
            effective[change.path] = change.content
    return effective


def replaceable_paths(
    existing: dict[str, str],
    effective: dict[str, str],
    previous_changeset: ChangeSet,
) -> set[str]:
    """Paths a CREATE edit may replace wholesale: files that exist
    in the effective state only because the previous changeset
    created them. They are not in the base snapshot (not on disk),
    so replacing the pending entry is unambiguous; a path the base
    snapshot holds keeps the create collision, as before."""
    previous = {change.path for change in previous_changeset.changes}
    return (previous & set(effective)) - set(existing)


def compose_replacement(
    previous_changeset: ChangeSet, existing: dict[str, str], edits: ChangeSet
) -> ChangeSet:
    """The replacement is the previous changeset with the edits
    applied: an edit wins over the previous change for its path, a
    delete of a base file stays a delete, and a delete of a file the
    previous changeset created removes that change outright (relative
    to the base the file never exists)."""
    merged = {change.path: change for change in previous_changeset.changes}
    for change in edits.changes:
        if change.operation == "delete" and change.path not in existing:
            merged.pop(change.path, None)
        else:
            merged[change.path] = change
    if not merged:
        raise RepairableOutputError(
            "Replacement is empty after composing the edits",
            model_message=(
                "Your edits remove every file, leaving an empty "
                "replacement, which is not a valid fix. Keep at least "
                "one change: the remaining files must still implement "
                "the task."
            ),
            details={"reason": "empty-replacement"},
        )
    return ChangeSet(changes=list(merged.values()))


def check_delete_targets(effective_paths: Collection[str], edits: ChangeSet) -> None:
    """A delete edit must name a file of the effective state.

    The effective state is the base files with the previous changeset
    applied — the state the model's edits were written against.
    Deleting anything else is not a silent no-op: the failure is
    repairable, so the model is told the path does not exist there
    and can correct the reply.
    """
    for change in edits.changes:
        if change.operation == "delete" and change.path not in effective_paths:
            raise RepairableOutputError(
                f"Delete target does not exist: {change.path}",
                model_message=(
                    f"Your reply deletes {change.path}, which does not exist "
                    "in the effective state (the base files with the previous "
                    "changeset applied). Remove that delete, or delete a "
                    "file that exists there. Omitting a file never deletes it."
                ),
                details={"path": change.path, "reason": "delete-target-missing"},
            )


def check_completeness(previous: ChangeSet, edits: ChangeSet, replacement: ChangeSet) -> None:
    """Every previous path must survive composition or be deleted.

    Composition carries untouched previous changes over, so a path
    can only go missing here if composition is bypassed or broken;
    the guard turns that silent loss into a repairable error instead
    of a quietly smaller replacement.
    """
    kept = {change.path for change in replacement.changes}
    deleted = {change.path for change in edits.changes if change.operation == "delete"}
    missing = sorted(
        change.path
        for change in previous.changes
        if change.path not in kept and change.path not in deleted
    )
    if missing:
        raise RepairableOutputError(
            "Replacement drops previous files without an explicit delete",
            model_message=(
                "The replacement loses these files from the previous "
                "changeset without deleting them explicitly: "
                + ", ".join(missing)
                + ". Restore them, or delete each one explicitly if it "
                "must go."
            ),
            details={"missingPaths": missing},
        )


class BaseSnapshotRepository:
    def __init__(self, inner: RepositoryPort) -> None:
        self._inner = inner

    def list_tree(self, ref: str, prefix: str = "") -> tuple[str, ...]:
        return self._inner.list_tree(ref, prefix)

    def read_file(self, path: str, ref: str, max_bytes: int = 256_000) -> str:
        reader = getattr(self._inner, "read_base_file", self._inner.read_file)
        return reader(path, ref, max_bytes)


_PROVENANCE_PAIR_LEN = 2


DEFAULT_PROTECTED_CI_PATHS = (
    ".github/workflows/**",
    ".gitlab-ci.yml",
    "Jenkinsfile",
    "**/Dockerfile*",
)


def _matches_protected_pattern(path: str, pattern: str) -> bool:
    norm = path.replace("\\", "/").removeprefix("./")
    if pattern.endswith("/**"):
        prefix = pattern[:-3].rstrip("/")
        return norm == prefix or norm.startswith(f"{prefix}/")
    if pattern.startswith("**/"):
        suffix = pattern[3:]
        return fnmatch(PurePosixPath(norm).name, suffix) or fnmatch(norm, pattern)
    return fnmatch(norm, pattern)


def _protected_ci_settings(request: AgentRequest) -> tuple[bool, tuple[str, ...]]:
    project = request.context.get("project")
    if isinstance(project, str):
        try:
            project = json.loads(project)
        except json.JSONDecodeError:
            project = {}
    if not isinstance(project, dict):
        return False, DEFAULT_PROTECTED_CI_PATHS
    raw_ci = project.get("ci")
    ci_cfg: dict[str, object] = raw_ci if isinstance(raw_ci, dict) else {}
    default_auto = project.get("autoFixPipelineConfig", False)
    auto_fix = bool(ci_cfg.get("autoFixPipelineConfig", default_auto))
    raw_paths = ci_cfg.get("protectedPaths", project.get("protectedPaths"))
    if isinstance(raw_paths, list) and all(isinstance(p, str) and p.strip() for p in raw_paths):
        return auto_fix, tuple(p.strip() for p in raw_paths)
    return auto_fix, DEFAULT_PROTECTED_CI_PATHS


def check_protected_ci_paths(request: AgentRequest, changeset: ChangeSet) -> None:
    """Reject modifications to protected CI/pipeline files unless explicitly enabled."""
    auto_fix, patterns = _protected_ci_settings(request)
    if auto_fix:
        return
    blocked = [
        c.path
        for c in changeset.changes
        if any(_matches_protected_pattern(c.path, pat) for pat in patterns)
    ]
    if blocked:
        raise AgentExecutionError(
            "VALIDATION_FAILED",
            "Fix cannot modify protected CI/pipeline paths: " + ", ".join(blocked),
            AgentErrorOptions(category="VALIDATION", retryable=False, status="REJECTED"),
        )


def resolve_base_provenance(
    repository: object,
    ref: str,
    previous_changeset: ChangeSet | None = None,
) -> tuple[str, str] | None:
    """Resolve (head_sha, snapshot_fingerprint) from the repository port, or None."""
    resolver = getattr(repository, "base_snapshot_provenance", None)
    if not callable(resolver):
        return None
    result = resolver(ref, previous_changeset)
    if (
        isinstance(result, tuple)
        and len(result) == _PROVENANCE_PAIR_LEN
        and isinstance(result[0], str)
        and result[0].strip()
        and isinstance(result[1], str)
        and result[1].strip()
    ):
        return result[0], result[1]
    return None


def fix_metadata(run: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "taskItemId": run.item_id,
        "specArtifactId": run.spec.id,
        "specVersion": run.spec.version,
        "planArtifactId": run.plan.id,
        "planVersion": run.plan.version,
        "taskArtifactId": run.task.id,
        "taskVersion": run.task.version,
        "baseRef": run.ref,
        "revisionOf": run.code.id,
        "fixedReviewIds": [a.id for a in run.reports if a.type == "CODE_REVIEW"],
        "fixedTestReportIds": [a.id for a in run.reports if a.type == "TEST_REPORT"],
    }
    if run.base_commit_sha and run.base_snapshot_fingerprint:
        meta["baseCommitSha"] = run.base_commit_sha
        meta["baseSnapshotFingerprint"] = run.base_snapshot_fingerprint
    return meta
