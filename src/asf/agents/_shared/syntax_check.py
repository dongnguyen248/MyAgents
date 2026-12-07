from __future__ import annotations

import ast
import fnmatch
import json
import logging
import posixpath
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from asf.agents._shared.line_window import (
    DEFAULT_WINDOW_AFTER,
    DEFAULT_WINDOW_BEFORE,
    MAX_WINDOW_LINE_CHARS,
    LineSliceOptions,
    LineWindow,
    format_numbered_window,
)
from asf.agents._shared.security import redact_text
from asf.tools.yaml_syntax import check_yaml_syntax

__all__ = [
    "DEFAULT_MAX_CONTEXT_CHARS",
    "DEFAULT_MAX_DIAGNOSTICS",
    "HELM_TEMPLATE_DIR",
    "JSONC_SKIP_DIR",
    "JSONC_SKIP_FILENAMES",
    "RESOURCE_LIMIT_REASON",
    "SUPPORTED_SYNTAX_EXTENSIONS",
    "ContextWindows",
    "SkippedFile",
    "SyntaxCheckResult",
    "SyntaxDiagnostic",
    "SyntaxGateConfig",
    "SyntaxGateMode",
    "WindowLimits",
    "build_context_windows",
    "check_changeset_syntax",
    "inspect_changeset_syntax",
]

logger = logging.getLogger(__name__)
RESOURCE_LIMIT_REASON = "resource_limit"

SUPPORTED_SYNTAX_EXTENSIONS: frozenset[str] = frozenset({".py", ".json", ".yaml", ".yml"})
JSONC_SKIP_FILENAMES: tuple[str, ...] = ("tsconfig*.json", "jsconfig*.json")
JSONC_SKIP_DIR = ".vscode"
HELM_TEMPLATE_DIR = "templates"
DEFAULT_MAX_DIAGNOSTICS = 5
DEFAULT_MAX_CONTEXT_CHARS = 4000
_UTF8_BOM = "\ufeff"
_ENTRY_SEPARATOR = "\n\n"
_FOOTER_RESERVE_CHARS = 36
_READ_ONLY_HEADER = (
    "Read-only error context (post-edit excerpt; DO NOT copy line-number prefixes like '045 | ' "
    "into generated code):"
)


SyntaxGateMode = Literal["off", "observe", "enforce"]


@dataclass(frozen=True)
class SyntaxGateConfig:
    """Pure configuration passed to syntax validation."""

    mode: SyntaxGateMode = "enforce"
    exclude_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class SyntaxDiagnostic:
    """Structured syntax diagnostic for one post-edit file."""

    path: str
    line: int
    column: int | None
    message: str


@dataclass(frozen=True)
class SkippedFile:
    """File skipped by syntax checking due to safety/resource bounds."""

    path: str
    reason: str


@dataclass(frozen=True)
class SyntaxCheckResult:
    """Three-state outcome (ok | syntax_error | skipped) of syntax checking."""

    diagnostics: tuple[SyntaxDiagnostic, ...]
    skipped: tuple[SkippedFile, ...] = ()

    @property
    def status(self) -> Literal["ok", "syntax_error", "skipped"]:
        if self.diagnostics:
            return "syntax_error"
        if self.skipped:
            return "skipped"
        return "ok"


@dataclass(frozen=True)
class WindowLimits:
    """Budget and slice bounds for ``build_context_windows``."""

    before: int = DEFAULT_WINDOW_BEFORE
    after: int = DEFAULT_WINDOW_AFTER
    max_diagnostics: int = DEFAULT_MAX_DIAGNOSTICS
    max_chars: int = DEFAULT_MAX_CONTEXT_CHARS
    max_line_chars: int = MAX_WINDOW_LINE_CHARS


@dataclass(frozen=True)
class ContextWindows:
    """Bounded read-only context windows and truncation summary."""

    windows: tuple[tuple[SyntaxDiagnostic, LineWindow], ...]
    omitted_count: int
    rendered_prompt_block: str


def _should_skip_jsonc(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    if JSONC_SKIP_DIR in parts[:-1]:
        return True
    name = posixpath.basename(path)
    return any(fnmatch.fnmatch(name, pattern) for pattern in JSONC_SKIP_FILENAMES)


def _should_skip_helm(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    return HELM_TEMPLATE_DIR in parts[:-1]


def _safe_message(text: str) -> str:
    single_line = " ".join(text.splitlines()).strip()
    return redact_text(single_line)


def _generic_diagnostic(path: str, exc: BaseException) -> SyntaxDiagnostic:
    return SyntaxDiagnostic(
        path=path,
        line=1,
        column=None,
        message=_safe_message(f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__),
    )


def _check_python(path: str, content: str) -> list[SyntaxDiagnostic]:
    try:
        ast.parse(content, filename=path)
    except SyntaxError as exc:
        return [
            SyntaxDiagnostic(
                path=path,
                line=exc.lineno or 1,
                column=exc.offset,
                message=_safe_message(exc.msg or "invalid Python syntax"),
            )
        ]
    except (RecursionError, MemoryError, ValueError) as exc:
        return [_generic_diagnostic(path, exc)]
    return []


def _check_json(path: str, content: str) -> list[SyntaxDiagnostic]:
    if _should_skip_jsonc(path):
        return []
    cleaned = content.removeprefix(_UTF8_BOM)
    try:
        json.loads(cleaned)
    except json.JSONDecodeError as exc:
        return [
            SyntaxDiagnostic(
                path=path,
                line=exc.lineno or 1,
                column=exc.colno,
                message=_safe_message(exc.msg),
            )
        ]
    except (RecursionError, MemoryError, ValueError) as exc:
        return [_generic_diagnostic(path, exc)]
    return []


def _check_yaml(
    path: str,
    content: str,
) -> tuple[list[SyntaxDiagnostic], list[SkippedFile]]:
    if _should_skip_helm(path):
        return [], []
    try:
        outcome = check_yaml_syntax(content)
    except (RecursionError, MemoryError) as exc:
        logger.warning(
            "Syntax check skipped for %s (%s: %s)",
            redact_text(path),
            RESOURCE_LIMIT_REASON,
            type(exc).__name__,
        )
        return [], [SkippedFile(path=path, reason=RESOURCE_LIMIT_REASON)]
    if outcome.status == "ok":
        return [], []
    if outcome.status == "skipped":
        reason = outcome.reason or RESOURCE_LIMIT_REASON
        logger.warning("Syntax check skipped for %s (%s)", redact_text(path), redact_text(reason))
        return [], [SkippedFile(path=path, reason=reason)]
    return [
        SyntaxDiagnostic(
            path=path,
            line=outcome.line,
            column=outcome.column,
            message=_safe_message(outcome.message),
        )
    ], []


def _check_one_file(
    path: str,
    content: str,
) -> tuple[list[SyntaxDiagnostic], list[SkippedFile]]:
    ext = posixpath.splitext(path.lower())[1]
    if ext not in SUPPORTED_SYNTAX_EXTENSIONS:
        return [], []
    if ext == ".py":
        return _check_python(path, content), []
    if ext == ".json":
        return _check_json(path, content), []
    return _check_yaml(path, content)


def _matches_exclude(path: str, exclude_paths: Sequence[str]) -> bool:
    if not exclude_paths:
        return False
    norm = path.replace("\\", "/").lstrip("/")
    return any(fnmatch.fnmatch(norm, pattern) for pattern in exclude_paths)


def inspect_changeset_syntax(
    files: Mapping[str, str],
    exclude_paths: Sequence[str] = (),
) -> SyntaxCheckResult:
    """Check post-edit file contents, returning ok | syntax_error | skipped."""
    diagnostics: list[SyntaxDiagnostic] = []
    skipped: list[SkippedFile] = []
    for path, content in files.items():
        if _matches_exclude(path, exclude_paths):
            continue
        file_diags, file_skipped = _check_one_file(path, content)
        diagnostics.extend(file_diags)
        skipped.extend(file_skipped)
    diagnostics.sort(key=lambda item: (item.path, item.line, item.column or 0, item.message))
    skipped.sort(key=lambda item: (item.path, item.reason))
    return SyntaxCheckResult(diagnostics=tuple(diagnostics), skipped=tuple(skipped))


def check_changeset_syntax(files: Mapping[str, str]) -> tuple[SyntaxDiagnostic, ...]:
    """Check post-edit file contents for syntax errors, sorted deterministically."""
    return inspect_changeset_syntax(files).diagnostics


def _format_entry(diag: SyntaxDiagnostic, window: LineWindow) -> str:
    col_part = f":{diag.column}" if diag.column is not None else ""
    return f"{diag.path}:{diag.line}{col_part} - {diag.message}\n{window.rendered}"


def _render_prompt_block(entries: list[str], omitted: int) -> str:
    body = "\n\n".join(entries)
    footer = f"\n\n({omitted} other errors omitted)" if omitted > 0 else ""
    if not body:
        return f"{_READ_ONLY_HEADER}{footer}"
    return f"{_READ_ONLY_HEADER}\n\n{body}{footer}"


def build_context_windows(
    diagnostics: Sequence[SyntaxDiagnostic],
    files: Mapping[str, str],
    limits: WindowLimits | None = None,
) -> ContextWindows:
    """Build bounded, redacted, line-numbered context windows for repair prompts."""
    cfg = limits or WindowLimits()
    selected: list[tuple[SyntaxDiagnostic, LineWindow]] = []
    entries: list[str] = []
    used_chars = len(_READ_ONLY_HEADER) + _FOOTER_RESERVE_CHARS
    for diag in diagnostics[: cfg.max_diagnostics]:
        opts = LineSliceOptions(
            before=cfg.before,
            after=cfg.after,
            max_line_chars=cfg.max_line_chars,
            column=diag.column,
        )
        window = format_numbered_window(diag.path, files.get(diag.path, ""), diag.line, opts)
        entry = _format_entry(diag, window)
        step_chars = len(entry) + len(_ENTRY_SEPARATOR)
        if entries and used_chars + step_chars > cfg.max_chars:
            break
        selected.append((diag, window))
        entries.append(entry)
        used_chars += step_chars
    omitted = max(0, len(diagnostics) - len(selected))
    return ContextWindows(
        windows=tuple(selected),
        omitted_count=omitted,
        rendered_prompt_block=_render_prompt_block(entries, omitted),
    )
