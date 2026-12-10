from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from time import perf_counter
from typing import TYPE_CHECKING, Any

from asf.agents._shared.limits import (
    MAX_FILE_SIZE_BYTES,
    check_changeset_limits,
    check_file_size,
)
from asf.agents._shared.paths import check_denied_paths, find_out_of_scope
from asf.agents._shared.security import redact_text, scan_secrets

if TYPE_CHECKING:
    from asf.agents._shared.syntax_check import (
        SyntaxCheckResult,
        SyntaxGateConfig,
        SyntaxGateMode,
    )
    from asf.contracts.models import AgentRequest
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.ports import (
    FileNotFoundInRepository,
    FileTooLargeError,
    RepositoryError,
    RepositoryPort,
)

__all__ = [
    "ImplementContext",
    "FixContext",
    "ValidationOptions",
    "changeset_secret_issues",
    "generate_changeset",
    "normalize_changeset_operations",
    "observe_syntax_gate",
    "build_validation_options",
    "syntax_gate_from_request",
    "syntax_stats_for_request",
    "validate_and_observe_changeset",
    "validate_changeset",
    "validate_changeset_with_options",
]

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ValidationOptions:
    """Pure options for ``validate_changeset_with_options``."""

    expected_files: Sequence[str]
    ref: str
    repository: RepositoryPort
    syntax_gate: SyntaxGateConfig | None = None
    syntax_stats: Any = None


@dataclass(frozen=True)
class ImplementContext:
    """Context for the ImplementAgent LLM prompt."""

    task_id: str
    spec_summary: str
    plan_summary: str
    task_summary: str
    expected_files: tuple[str, ...]
    existing_files: dict[str, str]  # path -> content


@dataclass(frozen=True)
class FixContext:
    """Context for the FixAgent LLM prompt."""

    task_id: str
    spec_summary: str
    plan_summary: str
    task_summary: str
    expected_files: tuple[str, ...]
    existing_files: dict[str, str]
    review_findings: tuple[dict[str, Any], ...]  # serialized findings
    previous_changeset: ChangeSet | None
    # Why the previous fix attempt was rejected, when this execution
    # re-attempts a fix (step retry or a resumed run): the model must
    # correct that specific failure instead of repeating it.
    previous_error: str | None = None
    # Bounded repository map (tree + neighbour outlines); "" when
    # the assembly disabled it.
    repo_map: str = ""
    attempt_history: tuple[str, ...] = ()
    error_windows: dict[str, str] = field(default_factory=dict)
    fix_attempt: int = 1
    rollback_note: str = ""
    operator_guidance: str = ""


def generate_changeset(
    files: dict[str, str | None],
    *,
    base_files: dict[str, str] | None = None,
) -> ChangeSet:
    """Generate a ChangeSet from a dict of path -> content.

    A None content means delete. Raises ValueError when no changes
    would be generated (empty input or all modifications are no-ops):
    per D12, ChangeSet requires min_length=1.
    """
    base = base_files or {}
    changes: list[FileChange] = []
    for path, content in files.items():
        change = _change_for(path, content, base)
        if change is not None:
            changes.append(change)
    if not changes:
        raise ValueError(
            "generate_changeset: no changes produced (empty input or all modifications are no-ops)"
        )
    return ChangeSet(changes=changes)


def _change_for(path: str, content: str | None, base: dict[str, str]) -> FileChange | None:
    if content is None:
        return FileChange(path=path, operation="delete", content=None)
    if path in base:
        if base[path] != content:
            return FileChange(path=path, operation="modify", content=content)
        return None
    return FileChange(path=path, operation="create", content=content)


def normalize_changeset_operations(
    changeset: ChangeSet,
    ref: str,
    repository: RepositoryPort,
) -> ChangeSet:
    """Align each change's operation with the repository's actual state.

    A change carries the file's FULL new content, so "create" and
    "modify" are two labels for one intent — set this path to this
    content. The label still gets picked wrong in practice: the fix
    contract asks for a replacement relative to the ORIGINAL base ref
    (where the file did not exist yet, so "create" reads correctly),
    while a local workspace folder already holds the implemented file.
    Rejecting the whole changeset for the label alone wastes the run,
    so rewrite the label to match reality. A delete of a file that
    does not exist is already satisfied and drops out. Genuine
    violations (scope, denied paths, content) are still caught by
    :func:`validate_changeset` afterwards.
    """
    changes: list[FileChange] = []
    for change in changeset.changes:
        try:
            repository.read_file(change.path, ref, max_bytes=MAX_FILE_SIZE_BYTES)
            exists = True
        except FileNotFoundInRepository:
            exists = False
        except FileTooLargeError:
            exists = True  # Present, just large; validation flags the size.
        except RepositoryError:
            changes.append(change)  # Cannot tell; leave it for validation.
            continue
        if change.operation == "delete":
            if exists:
                changes.append(change)
            continue
        operation = "modify" if exists else "create"
        changes.append(
            change
            if change.operation == operation
            else change.model_copy(update={"operation": operation})
        )
    # If every change dropped out (only deletes of missing files), keep
    # the original so validation can report the real problem instead of
    # an empty changeset.
    return ChangeSet(changes=changes) if changes else changeset


def _post_edit_files(changeset: ChangeSet) -> dict[str, str]:
    return {
        change.path: change.content
        for change in changeset.changes
        if change.operation in ("create", "modify") and change.content is not None
    }


def _count_target_files(files: Mapping[str, str], exclude_paths: Sequence[str]) -> int:
    import posixpath

    from asf.agents._shared.syntax_check import SUPPORTED_SYNTAX_EXTENSIONS, _matches_exclude

    return sum(
        1
        for path in files
        if posixpath.splitext(path.lower())[1] in SUPPORTED_SYNTAX_EXTENSIONS
        and not _matches_exclude(path, exclude_paths)
    )


def _record_gate_timing(
    stats: Any,
    result: SyntaxCheckResult,
    files_checked: int,
    elapsed_ms: float,
) -> None:
    if stats is None:
        return
    stats.checked = 1
    stats.files_checked = max(stats.files_checked, files_checked)
    stats.check_duration_ms += elapsed_ms
    stats.skipped += len(result.skipped)


def _syntax_issues_for(
    changeset: ChangeSet,
    syntax_gate: SyntaxGateConfig | None,
    syntax_stats: Any = None,
) -> list[dict[str, Any]]:
    from asf.agents._shared.syntax_check import SyntaxGateConfig, inspect_changeset_syntax

    cfg = syntax_gate or SyntaxGateConfig()
    if cfg.mode != "enforce":
        return []
    files = _post_edit_files(changeset)
    files_checked = _count_target_files(files, cfg.exclude_paths)
    t0 = perf_counter()
    result = inspect_changeset_syntax(files, exclude_paths=cfg.exclude_paths)
    elapsed_ms = (perf_counter() - t0) * 1000.0
    _record_gate_timing(syntax_stats, result, files_checked, elapsed_ms)
    if result.status != "syntax_error":
        return []
    if syntax_stats is not None:
        syntax_stats.detected = 1
    return [
        {
            "path": diag.path,
            "line": diag.line,
            "column": diag.column,
            "message": diag.message,
        }
        for diag in result.diagnostics
    ]


def syntax_gate_from_request(
    request: AgentRequest,
    *,
    default_mode: SyntaxGateMode = "observe",
) -> SyntaxGateConfig:
    """Resolve project ``syntaxGate`` config for an agent request (default observe in CP2)."""
    from asf.agents._shared.syntax_check import SyntaxGateConfig
    from asf.configuration.project import syntax_gate_of

    project = request.context.get("project")
    if not isinstance(project, dict):
        return SyntaxGateConfig(mode=default_mode)
    cfg = project.get("configuration")
    if not isinstance(cfg, dict):
        return SyntaxGateConfig(mode=default_mode)
    return syntax_gate_of(cfg, default_mode=default_mode)


def syntax_stats_for_request(request: AgentRequest) -> Any:
    """Create per-run syntax-gate stats unless project config sets mode='off'."""
    from asf.agents._shared.repair import SyntaxGateStats

    cfg = syntax_gate_from_request(request)
    if cfg.mode == "off":
        return None
    return SyntaxGateStats(mode=cfg.mode)


def build_validation_options(
    request: AgentRequest,
    expected_files: Sequence[str],
    ref: str,
    repository: RepositoryPort,
) -> ValidationOptions:
    """Build ``ValidationOptions`` with the project's resolved ``syntaxGate`` config."""
    return ValidationOptions(
        expected_files=expected_files,
        ref=ref,
        repository=repository,
        syntax_gate=syntax_gate_from_request(request),
    )


def _syntax_context_block(changeset: ChangeSet, issues: Mapping[str, Any]) -> str:
    raw = issues.get("syntaxIssues")
    if not isinstance(raw, list) or not raw:
        return ""
    from asf.agents._shared.syntax_check import SyntaxDiagnostic, build_context_windows

    diags = [
        SyntaxDiagnostic(
            path=str(item.get("path", "")),
            line=int(item.get("line", 1)),
            column=item.get("column"),
            message=str(item.get("message", "syntax error")),
        )
        for item in raw
        if isinstance(item, dict)
    ]
    if not diags:
        return ""
    return build_context_windows(diags, _post_edit_files(changeset)).rendered_prompt_block


def validate_and_observe_changeset(
    changeset: ChangeSet,
    options: ValidationOptions,
    error_message: str,
) -> None:
    """Validate a changeset, emit observe logs if configured, or raise RepairableOutputError."""
    from asf.agents._shared.repair import RepairableOutputError, summarize_validation_issues

    issues = validate_changeset_with_options(changeset, options)
    if issues:
        summary = f"{error_message}: {summarize_validation_issues(issues)}"
        context_block = _syntax_context_block(changeset, issues)
        model_message = f"{summary}\n\n{context_block}" if context_block else summary
        raise RepairableOutputError(
            error_message,
            model_message=model_message,
            details=issues,
        )
    if options.syntax_gate is not None and options.syntax_gate.mode == "observe":
        observe_syntax_gate(changeset, options.syntax_gate, options.syntax_stats)


def observe_syntax_gate(
    changeset: ChangeSet,
    syntax_gate: SyntaxGateConfig,
    syntax_stats: Any = None,
) -> SyntaxCheckResult:
    """Run syntax check in observe mode and log redacted diagnostics without blocking."""
    from asf.agents._shared.syntax_check import inspect_changeset_syntax

    files = _post_edit_files(changeset)
    files_checked = _count_target_files(files, syntax_gate.exclude_paths)
    t0 = perf_counter()
    result = inspect_changeset_syntax(files, exclude_paths=syntax_gate.exclude_paths)
    elapsed_ms = (perf_counter() - t0) * 1000.0
    _record_gate_timing(syntax_stats, result, files_checked, elapsed_ms)
    if result.status == "syntax_error":
        if syntax_stats is not None:
            syntax_stats.observed_detected = 1
        summary = ", ".join(f"{redact_text(d.path)}:{d.line}" for d in result.diagnostics)
        extra = {"syntax_gate": syntax_stats.to_dict()} if syntax_stats is not None else None
        _logger.info("Syntax gate (observe): %s", summary, extra=extra)
    return result


def validate_changeset_with_options(
    changeset: ChangeSet,
    options: ValidationOptions,
) -> dict[str, Any] | None:
    """Purely validate generated files against base, scope, limits, and syntax."""
    if not changeset.changes:
        return {"emptyChangeSet": "Change set must not be empty"}
    issues: dict[str, Any] = {}
    out_of_scope = find_out_of_scope(changeset, set(options.expected_files))
    if out_of_scope:
        issues["outOfScopePaths"] = out_of_scope
    for change in changeset.changes:
        _validate_change(change, options.ref, options.repository, issues)
    limit_issues = check_changeset_limits(changeset)
    if limit_issues:
        issues["limitIssues"] = limit_issues
    syntax_issues = _syntax_issues_for(changeset, options.syntax_gate, options.syntax_stats)
    if syntax_issues:
        issues["syntaxIssues"] = syntax_issues
    return issues or None


def validate_changeset(
    changeset: ChangeSet,
    expected_files: list[str],
    ref: str,
    repository: RepositoryPort,
) -> dict[str, Any] | None:
    """Validate generated files against the unchanged base, scope and content limits."""
    options = ValidationOptions(
        expected_files=expected_files,
        ref=ref,
        repository=repository,
    )
    return validate_changeset_with_options(changeset, options)


def _validate_change(
    change: FileChange,
    ref: str,
    repository: RepositoryPort,
    issues: dict[str, Any],
) -> None:
    _denied_path_issues(change, issues)
    if change.content is not None:
        _content_issues(change, issues)
    _existence_issues(change, ref, repository, issues)


def _denied_path_issues(change: FileChange, issues: dict[str, Any]) -> None:
    for issue in check_denied_paths(change.path, None):
        if "always denied" in issue:
            issues.setdefault("deniedPaths", []).append({"path": change.path, "reason": issue})


def _content_issues(change: FileChange, issues: dict[str, Any]) -> None:
    content = change.content or ""
    if "\x00" in content:
        _add_content_issue(issues, change.path, "content contains NUL bytes")
    _size_issues(change, issues)
    if not content.strip():
        _add_content_issue(issues, change.path, "content is whitespace-only")


def _size_issues(change: FileChange, issues: dict[str, Any]) -> None:
    try:
        size = len((change.content or "").encode("utf-8"))
    except UnicodeEncodeError:
        _add_content_issue(issues, change.path, "content is not valid UTF-8")
        return
    for issue in check_file_size(size, change.path):
        _add_content_issue(issues, change.path, issue)


def _add_content_issue(issues: dict[str, Any], path: str, issue: str) -> None:
    issues.setdefault("contentIssues", []).append({"path": path, "issue": issue})


def _existence_issues(
    change: FileChange,
    ref: str,
    repository: RepositoryPort,
    issues: dict[str, Any],
) -> None:
    try:
        repository.read_file(change.path, ref, max_bytes=MAX_FILE_SIZE_BYTES)
    except FileNotFoundInRepository:
        if change.operation in ("modify", "delete"):
            issues.setdefault("missingPaths", []).append(
                {
                    "path": change.path,
                    "operation": change.operation,
                    "reason": "file does not exist at ref",
                }
            )
    except FileTooLargeError:
        _add_content_issue(issues, change.path, "file too large to verify existence")
    else:
        if change.operation == "create":
            issues.setdefault("existingPaths", []).append(
                {
                    "path": change.path,
                    "operation": "create",
                    "reason": "file already exists at ref",
                }
            )


def changeset_secret_issues(changeset: ChangeSet) -> list[dict[str, Any]]:
    return [
        {"path": change.path, "pattern": match.pattern_name, "line": match.line_number}
        for change in changeset.changes
        if change.content is not None
        for match in scan_secrets(change.content, change.path)
    ]
