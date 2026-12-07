from __future__ import annotations

import fnmatch
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from asf.agents._shared.line_window import LineSliceOptions, format_numbered_window
from asf.agents._shared.paths import validate_relative_path
from asf.common.constants.limits import (
    DEFAULT_STATIC_GATE_TIMEOUT_SECONDS,
    MAX_STATIC_FINDING_CHARS,
    MAX_STATIC_FINDINGS,
)
from asf.common.constants.paths import (
    DEFAULT_PROTECTED_CONFIG_PATHS,
    IMPLICIT_TOOL_CONFIG_PATHS,
)
from asf.contracts.models import Artifact
from asf.tools.changeset import ChangeSet
from asf.tools.ports import CommandSpec

FORBIDDEN_AUTOFIX_FLAGS: frozenset[str] = frozenset(
    {"--fix", "--write", "--in-place", "-i", "--unsafe-fixes"}
)
_SHELL_METACHARS: frozenset[str] = frozenset({";", "|", "&", "`", "$", ">", "<"})
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")
_CONTROL_CHAR_MAX: int = 32
_DEL_CHAR_CODE: int = 127
_SCRIPT_SUFFIXES: tuple[str, ...] = (".py", ".sh", ".js", ".ts", ".mjs", ".cjs")
_EPOCH_UTC: datetime = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class StaticCheckSpec:
    name: str
    command: CommandSpec
    violation_exit_codes: tuple[int, ...] = (1,)
    file_scoped: bool = True


@dataclass(frozen=True)
class StaticGateConfig:
    mode: Literal["off", "observe", "enforce"] = "observe"
    checks: tuple[StaticCheckSpec, ...] = ()
    exclude_paths: tuple[str, ...] = ()
    protected_config_paths: tuple[str, ...] = ()
    total_timeout_seconds: int = DEFAULT_STATIC_GATE_TIMEOUT_SECONDS


@dataclass(frozen=True)
class StaticViolation:
    check_name: str
    path: str | None
    line: int | None
    column: int | None
    code: str
    message: str
    source: Literal["static-gate", "static-gate-config"] = "static-gate"


@dataclass(frozen=True)
class StaticCheckOutcome:
    name: str
    status: Literal["passed", "violations", "infra_failure", "timeout"]
    duration_ms: float
    exit_code: int | None
    violations: tuple[StaticViolation, ...] = ()
    tail: str = ""


@dataclass(frozen=True)
class StaticGateStats:
    checked: int = 0
    passed: int = 0
    blocked_review: int = 0
    infra_failures: int = 0
    observed: int = 0
    observed_violations: int = 0
    skipped: int = 0
    review_calls_saved: int = 0
    static_gate_fix_rounds: int = 0


def validate_static_check_command(command: CommandSpec) -> None:
    """Reject any autofix flag in a static check command."""
    for arg in command.argv:
        if arg in FORBIDDEN_AUTOFIX_FLAGS:
            raise ValueError(f"Forbidden autofix flag in static check command: {arg}")
        if any(arg.startswith(f"{flag}=") for flag in FORBIDDEN_AUTOFIX_FLAGS):
            raise ValueError(f"Forbidden autofix flag in static check command: {arg}")


def _check_empty_or_control(raw_path: str) -> str | None:
    if not isinstance(raw_path, str) or not raw_path:
        return f"Unsafe target path for static check: {raw_path!r}"
    for ch in raw_path:
        if ord(ch) < _CONTROL_CHAR_MAX or ord(ch) == _DEL_CHAR_CODE:
            return f"Control character in static check path: {raw_path!r}"
    return None


def _check_forbidden_chars_or_root(raw_path: str) -> str | None:
    for ch in raw_path:
        if ch in _SHELL_METACHARS:
            return f"Shell metacharacter in static check path: {raw_path!r}"
    if "\\" in raw_path or raw_path.startswith("/") or _DRIVE_LETTER_RE.match(raw_path):
        return f"Non-relative POSIX path rejected: {raw_path!r}"
    return None


def _check_path_segments(raw_path: str) -> str | None:
    for segment in raw_path.split("/"):
        if not segment or segment == ".." or segment.startswith("-"):
            return f"Unsafe path segment in static check path: {raw_path!r}"
    return None


_RAW_PATH_VALIDATORS: tuple[Callable[[str], str | None], ...] = (
    _check_empty_or_control,
    _check_forbidden_chars_or_root,
    _check_path_segments,
)


def _check_raw_path_safety(raw_path: str) -> None:
    for validator in _RAW_PATH_VALIDATORS:
        error = validator(raw_path)
        if error is not None:
            raise ValueError(error)


def _validate_target_file(raw_path: str, resolved_root: Path) -> str:
    _check_raw_path_safety(raw_path)
    issues = validate_relative_path(raw_path)
    if not isinstance(issues, list) or issues:
        detail = "; ".join(issues) if isinstance(issues, list) else "invalid validator result"
        raise ValueError(detail)
    resolved_target = (resolved_root / raw_path).resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise ValueError(f"Path escapes workspace root: {raw_path!r}")
    return raw_path


def build_safe_check_argv(
    command: CommandSpec,
    files: Sequence[str],
    *,
    workspace_root: Path,
) -> tuple[str, ...]:
    """Build a safe argv tuple by validating the command and target files."""
    validate_static_check_command(command)
    resolved_root = workspace_root.resolve()
    safe_files = [_validate_target_file(path, resolved_root) for path in files]
    file_args = ("--", *safe_files) if safe_files else ()
    if "{files}" in command.argv:
        built: list[str] = []
        for arg in command.argv:
            if arg == "{files}":
                built.extend(file_args)
            else:
                built.append(arg)
        return tuple(built)
    return (*command.argv, *file_args)


def _extract_command_config_paths(argv: Sequence[str]) -> list[str]:
    if not argv:
        return []
    extracted: list[str] = []
    for arg in argv:
        if arg.startswith("-"):
            continue
        tool = Path(arg.replace("\\", "/")).name
        if tool == "npm" and "run" in argv:
            extracted.extend(IMPLICIT_TOOL_CONFIG_PATHS["npm"])
        elif tool in IMPLICIT_TOOL_CONFIG_PATHS and tool != "npm":
            extracted.extend(IMPLICIT_TOOL_CONFIG_PATHS[tool])
    _collect_flag_and_script_paths(argv, extracted)
    return extracted


def _collect_flag_and_script_paths(argv: Sequence[str], extracted: list[str]) -> None:
    expect_config_value = False
    for arg in argv[1:]:
        if expect_config_value:
            extracted.append(arg)
            expect_config_value = False
            continue
        if arg in ("--config", "-c"):
            expect_config_value = True
            continue
        if arg.startswith("--config="):
            extracted.append(arg.split("=", 1)[1])
            continue
        if not arg.startswith("-") and arg.endswith(_SCRIPT_SUFFIXES):
            extracted.append(arg)


def find_protected_config_changes(
    changeset: ChangeSet,
    config: StaticGateConfig,
) -> tuple[str, ...]:
    """Return ChangeSet paths that touch protected static-gate config files."""
    patterns: list[str] = list(DEFAULT_PROTECTED_CONFIG_PATHS)
    for check in config.checks:
        patterns.extend(_extract_command_config_paths(check.command.argv))
    for pattern in config.protected_config_paths:
        if not pattern.startswith("!"):
            patterns.append(pattern)
    matched: list[str] = []
    for change in changeset.changes:
        normalized = change.path.replace("\\", "/")
        if any(fnmatch.fnmatchcase(normalized, pat) for pat in patterns):
            matched.append(change.path)
    return tuple(dict.fromkeys(matched))


def _format_finding(
    violation: StaticViolation,
    post_files: Mapping[str, str],
    remaining_budget: int,
) -> dict[str, Any] | None:
    prefix = f"[{violation.check_name}] "
    code_part = f"{violation.code}: " if violation.code else ""
    description = f"{prefix}{code_part}{violation.message}"
    suggestion = ""
    if violation.path and violation.line and violation.path in post_files:
        window = format_numbered_window(
            violation.path,
            post_files[violation.path],
            violation.line,
            LineSliceOptions(column=violation.column),
        )
        suggestion = window.rendered
    if len(description) > remaining_budget:
        return None
    if len(description) + len(suggestion) > remaining_budget:
        suggestion = ""
    return {
        "severity": "ERROR",
        "path": violation.path,
        "line": violation.line,
        "description": description,
        "suggestion": suggestion,
    }


def _render_findings_summary(findings: Sequence[Mapping[str, Any]], omitted: int) -> str:
    lines: list[str] = []
    for item in findings:
        loc = f"{item['path']}:{item['line']} " if item.get("path") else ""
        lines.append(f"- {loc}{item['description']}")
    if omitted > 0:
        lines.append(f"{omitted} other violations omitted")
    return "\n".join(lines)


def _collect_capped_findings(
    violations: Sequence[StaticViolation],
    post_files: Mapping[str, str],
) -> tuple[list[dict[str, Any]], int]:
    findings: list[dict[str, Any]] = []
    budget = MAX_STATIC_FINDING_CHARS
    for violation in violations[:MAX_STATIC_FINDINGS]:
        finding = _format_finding(violation, post_files, budget)
        if finding is None:
            break
        budget -= len(finding["description"]) + len(finding["suggestion"])
        findings.append(finding)
    return findings, len(violations) - len(findings)


def build_static_review_artifact(
    *,
    violations: Sequence[StaticViolation],
    post_files: Mapping[str, str],
    link_metadata: Mapping[str, Any],
    artifact_id: str,
) -> Artifact:
    """Build a CODE_REVIEW artifact from static violations capped at 20 / 4000 chars."""
    findings, omitted = _collect_capped_findings(violations, post_files)
    rendered_text = _render_findings_summary(findings, omitted)
    return Artifact(
        id=artifact_id,
        type="CODE_REVIEW",
        name="CODE_REVIEW.md",
        version="1",
        content={
            "format": "json",
            "review": {"verdict": "CHANGES_REQUESTED", "findings": findings},
            "text": rendered_text,
        },
        created_by="static-gate",
        created_at=_EPOCH_UTC,
        metadata=dict(link_metadata),
    )
