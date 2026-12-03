"""Environment and baseline test-failure classification and summarization."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asf.agents._shared.security import redact_text
from asf.contracts.models import Artifact

_DIAGNOSTIC_TAIL_CHARS = 1500
_ENV_TAIL_CHARS = 900
_PYTEST_COLLECTION_ERROR_EXIT = 2
_SHELL_OR_COLLECTION_EXITS = frozenset({2, 126, 127})

_ENV_FAILURE_PATTERNS = (
    re.compile(r"command not found", re.IGNORECASE),
    re.compile(r"not recognized as an internal or external command", re.IGNORECASE),
    re.compile(r"ECONNREFUSED|connection refused|Can't connect to .* server", re.IGNORECASE),
    re.compile(
        r"Missing required environment variable|environment variable .* is not set",
        re.IGNORECASE,
    ),
    re.compile(r"KeyError:\s*'ASF_[A-Z0-9_]+'", re.IGNORECASE),
    re.compile(r"PermissionError:\s*\[Errno", re.IGNORECASE),
    re.compile(r"wrong tree|imported from .*site-packages", re.IGNORECASE),
    re.compile(r"ImportError:\s+cannot import name\b", re.IGNORECASE),
    re.compile(r"No module named ['\"]?(?:pytest|pip)\b", re.IGNORECASE),
)

_PYTEST_FAIL_PATH_RE = re.compile(r"^(?:FAILED|ERROR)\s+([^\s:]+)", re.MULTILINE)
_PYTEST_ASSERTION_RE = re.compile(r"\bAssertionError\b")
_PY_MODULE_NOT_FOUND_RE = re.compile(r"ModuleNotFoundError:\s+No module named\s+'([^']+)'")
_TRACEBACK_PATH_RE = re.compile(
    r'(?:File\s+"([^"]+)"|^([^\s:]+):\d+:\s+in\s+)',
    re.MULTILINE,
)
_WARNINGS_BLOCK_RE = re.compile(
    r"^=+ warnings summary =+.*?^-- Docs:[^\r\n]*\r?\n?",
    re.MULTILINE | re.DOTALL,
)


@dataclass(frozen=True)
class EnvFailureSummary:
    """Structured summary of an environment/baseline test failure."""

    kind: str
    missing_modules: tuple[str, ...]
    failing_targets_count: int
    first_error_line: str
    hint: str
    interpreter: str = ""
    interpreter_source: str = ""


def _strip_warnings_summary(output: str) -> str:
    return _WARNINGS_BLOCK_RE.sub("", output).strip()


def _unique_missing_modules(output: str) -> tuple[str, ...]:
    seen: list[str] = []
    for match in _PY_MODULE_NOT_FOUND_RE.finditer(output):
        mod = match.group(1).split(".")[0]
        if mod not in seen:
            seen.append(mod)
    return tuple(seen)


def _first_matching_line(output: str) -> str:
    for line in output.splitlines():
        stripped = line.strip()
        if "ModuleNotFoundError:" in stripped or "ImportError:" in stripped:
            return stripped
        if any(pat.search(stripped) for pat in _ENV_FAILURE_PATTERNS):
            return stripped
    return ""


def _missing_hint(
    missing: tuple[str, ...],
    target_count: int,
    interpreter: str,
    interpreter_source: str,
) -> str:
    mods_text = ", ".join(missing)
    src_note = f" ({interpreter_source})" if interpreter_source else ""
    interp_note = f" Interpreter: {interpreter}{src_note}." if interpreter else ""
    return (
        f"Missing Python modules in the test interpreter: {mods_text} "
        f"({target_count} target(s)).{interp_note} "
        "Install project extras into that environment or set configuration.sandboxPython."
    )


def summarize_env_failure(
    output: str,
    *,
    interpreter: str = "",
    interpreter_source: str = "",
    missing_modules: tuple[str, ...] = (),
) -> EnvFailureSummary:
    """Summarize an environment test failure without warning-summary noise."""
    cleaned = _strip_warnings_summary(output)
    missing = tuple(dict.fromkeys((*_unique_missing_modules(cleaned), *missing_modules)))
    targets = _PYTEST_FAIL_PATH_RE.findall(cleaned)
    first_err = _first_matching_line(cleaned)
    if missing:
        hint = _missing_hint(missing, len(targets), interpreter, interpreter_source)
        kind = "missing_module"
    else:
        hint = first_err or "Test command failed due to environment or baseline setup."
        kind = "env_error"
    return EnvFailureSummary(
        kind=kind,
        missing_modules=missing,
        failing_targets_count=len(targets),
        first_error_line=first_err,
        hint=redact_text(hint),
        interpreter=interpreter,
        interpreter_source=interpreter_source,
    )


def _changes_list(artifact: Artifact | None) -> list[Any]:
    if artifact is None or not isinstance(artifact.content, dict):
        return []
    cs = artifact.content.get("changeSet")
    if isinstance(cs, dict) and isinstance(cs.get("changes"), list):
        return list(cs["changes"])
    changes = artifact.content.get("changes")
    return changes if isinstance(changes, list) else []


def _changed_paths(code_artifact: Artifact | None) -> list[str]:
    return [
        str(c.get("path", ""))
        for c in _changes_list(code_artifact)
        if isinstance(c, dict) and c.get("path")
    ]


def _report_commands(report_artifact: Artifact | None) -> list[dict[str, Any]]:
    if report_artifact is None or not isinstance(report_artifact.content, dict):
        return []
    report = report_artifact.content.get("report")
    if not isinstance(report, dict):
        return []
    commands = report.get("commands")
    return [c for c in commands if isinstance(c, dict)] if isinstance(commands, list) else []


def _failing_commands(commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in commands if not c.get("skipped") and c.get("exitCode") not in (0, None)]


def _combined_output(cmd: dict[str, Any]) -> str:
    return f"{cmd.get('stdout') or ''}\n{cmd.get('stderr') or ''}"


def _is_cross_stack_unrelated(
    output: str,
    changed: list[str],
    stack_roots: tuple[str, ...] = ("apps/",),
) -> bool:
    failed_paths = _PYTEST_FAIL_PATH_RE.findall(output)
    if not changed or not failed_paths:
        return False
    all_backend_tests = all(p.startswith("tests/") for p in failed_paths)
    return all_backend_tests and all(any(p.startswith(r) for r in stack_roots) for p in changed)


def _stack_roots_of(code_artifact: Artifact | None) -> tuple[str, ...]:
    if code_artifact is not None and isinstance(code_artifact.metadata, dict):
        raw = code_artifact.metadata.get("stackRoots")
        if isinstance(raw, (list, tuple)) and raw:
            roots = tuple(str(r) for r in raw if isinstance(r, str) and r)
            if roots:
                return roots
    return ("apps/",)


def _traceback_hits_changed(output: str, changed: list[str]) -> bool:
    if not changed:
        return False
    norm_changed = [c.replace("\\", "/").lstrip("./") for c in changed]
    for file_quoted, file_pytest in _TRACEBACK_PATH_RE.findall(output):
        raw_path = (file_quoted or file_pytest).replace("\\", "/")
        if any(raw_path == c or raw_path.endswith("/" + c) for c in norm_changed):
            return True
    return False


def _stored_missing(cmd: dict[str, Any]) -> tuple[str, ...]:
    raw = cmd.get("missingModules") or ()
    return tuple(str(m) for m in raw if isinstance(m, str))


def _missing_external_module(cmd: dict[str, Any], output: str, changed: list[str]) -> bool:
    if cmd.get("exitCode") != _PYTEST_COLLECTION_ERROR_EXIT:
        return False
    missing = tuple(dict.fromkeys((*_unique_missing_modules(output), *_stored_missing(cmd))))
    if not missing:
        return False
    changed_parts = {part.lower() for p in changed for part in Path(p).with_suffix("").parts}
    if any(mod.lower() in changed_parts for mod in missing):
        return False
    return not _traceback_hits_changed(output, changed)


def _is_env_pattern_match(cmd: dict[str, Any], output: str) -> bool:
    if (
        _PYTEST_ASSERTION_RE.search(output)
        and cmd.get("exitCode") not in _SHELL_OR_COLLECTION_EXITS
    ):
        return False
    return any(pat.search(output) for pat in _ENV_FAILURE_PATTERNS)


def _format_env_failure_message(cmd: dict[str, Any], output: str) -> tuple[str, EnvFailureSummary]:
    argv = " ".join(str(a) for a in cmd.get("argv", []))
    summary = summarize_env_failure(
        output,
        interpreter=str(cmd.get("interpreter") or ""),
        interpreter_source=str(cmd.get("interpreterSource") or ""),
        missing_modules=_stored_missing(cmd),
    )
    if summary.missing_modules:
        return f"Environment/baseline test failure in '{argv}': {summary.hint}", summary
    cleaned_tail = redact_text(_strip_warnings_summary(output))[-_ENV_TAIL_CHARS:]
    return f"Environment/baseline test failure in '{argv}': {summary.hint}\n{cleaned_tail}", summary


def classify_test_env_failure_details(
    report_artifact: Artifact | None,
    code_artifact: Artifact | None,
) -> tuple[bool, str, EnvFailureSummary | None]:
    """Detect environment/baseline failures and return a structured summary."""
    changed = _changed_paths(code_artifact)
    stack_roots = _stack_roots_of(code_artifact)
    for cmd in _failing_commands(_report_commands(report_artifact)):
        output = _combined_output(cmd)
        if not (
            _is_env_pattern_match(cmd, output)
            or _missing_external_module(cmd, output, changed)
            or _is_cross_stack_unrelated(output, changed, stack_roots)
        ):
            continue
        message, summary = _format_env_failure_message(cmd, output)
        return True, message[:_DIAGNOSTIC_TAIL_CHARS], summary
    return False, "", None


def classify_test_env_failure(
    report_artifact: Artifact | None,
    code_artifact: Artifact | None,
) -> tuple[bool, str]:
    """Detect environment/baseline failures that a code fix cannot resolve."""
    is_env, msg, _ = classify_test_env_failure_details(report_artifact, code_artifact)
    return is_env, msg
