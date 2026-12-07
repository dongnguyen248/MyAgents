from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence

from asf.agents._shared.report_tail import tail_text
from asf.agents._shared.security import redact_text
from asf.common.constants.limits import MAX_STATIC_TAIL_LINES
from asf.orchestrator.static_gate import (
    StaticCheckOutcome,
    StaticCheckSpec,
    StaticViolation,
)
from asf.tools.ports import CommandResult

_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]+-----.*?-----END [A-Z0-9 ]+-----",
    re.DOTALL,
)
_MYPY_RE = re.compile(
    r"^(.+?):(\d+):(?:(\d+):)?\s*(?:error|warning|note):\s*(.+?)(?:\s+\[([a-zA-Z0-9_-]+)\])?\s*$"
)
_TSC_RE = re.compile(r"^(.+?)\((\d+),(\d+)\):\s*(?:error|warning)\s+(TS\d+):\s*(.+?)\s*$")
_RUFF_CONCISE_RE = re.compile(
    r"^(.+?):(\d+):(?:(\d+):)?\s*([A-Z][A-Z0-9_-]*)\s+(?:\[\*\]\s+)?(.+?)\s*$"
)
_GENERIC_LOC_RE = re.compile(r"^(.+?):(\d+):(?:(\d+):)?\s+(.+?)\s*$")


def _redact_output(text: str) -> str:
    without_pem = _PEM_BLOCK_RE.sub("[REDACTED_PEM]", text)
    return redact_text(without_pem)


def _combine_output(stdout: str, stderr: str) -> str:
    if stdout and stderr:
        return f"{stdout}\n{stderr}"
    return stdout or stderr


def _safe_int_field(mapping: Mapping[str, object], key: str) -> int | None:
    value = mapping.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _extract_ruff_location(item: Mapping[str, object]) -> tuple[int | None, int | None]:
    raw_loc = item.get("location")
    if not isinstance(raw_loc, dict):
        return None, None
    return _safe_int_field(raw_loc, "row"), _safe_int_field(raw_loc, "column")


def _extract_ruff_text_fields(item: Mapping[str, object]) -> tuple[str, str, str] | None:
    raw_filename = item.get("filename")
    if not isinstance(raw_filename, str) or not raw_filename:
        return None
    path = raw_filename.replace("\\", "/")
    code = str(item.get("code") or "")
    message = _redact_output(str(item.get("message") or ""))
    return path, code, message


def _parse_ruff_json_item(check_name: str, item: object) -> StaticViolation | None:
    if not isinstance(item, dict):
        return None
    fields = _extract_ruff_text_fields(item)
    if fields is None:
        return None
    path, code, message = fields
    row, col = _extract_ruff_location(item)
    return StaticViolation(
        check_name=check_name,
        path=path,
        line=row,
        column=col,
        code=code,
        message=message,
    )


def _parse_ruff_json(check_name: str, text: str) -> list[StaticViolation] | None:
    if not text.lstrip().startswith("["):
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, list):
        return None
    violations: list[StaticViolation] = []
    for item in parsed:
        violation = _parse_ruff_json_item(check_name, item)
        if violation is not None:
            violations.append(violation)
    return violations


def _parse_line(check_name: str, line: str) -> StaticViolation | None:
    for regex, kind in (
        (_MYPY_RE, "mypy"),
        (_TSC_RE, "tsc"),
        (_RUFF_CONCISE_RE, "ruff"),
        (_GENERIC_LOC_RE, "generic"),
    ):
        match = regex.match(line)
        if not match:
            continue
        return _build_line_violation(check_name, kind, match)
    return None


def _build_line_violation(check_name: str, kind: str, match: re.Match[str]) -> StaticViolation:
    path = match.group(1).replace("\\", "/")
    line_no = int(match.group(2))
    col_raw = match.group(3)
    col_no = int(col_raw) if col_raw else None
    if kind == "mypy":
        code, message = match.group(5) or "", match.group(4)
    elif kind in ("tsc", "ruff"):
        code, message = match.group(4), match.group(5)
    else:
        code, message = "", match.group(4)
    return StaticViolation(check_name, path, line_no, col_no, code, message)


def _parse_violations(check_name: str, redacted_text: str) -> tuple[StaticViolation, ...]:
    json_violations = _parse_ruff_json(check_name, redacted_text)
    if json_violations is not None:
        return tuple(json_violations)
    parsed: list[StaticViolation] = []
    for raw_line in redacted_text.splitlines():
        violation = _parse_line(check_name, raw_line)
        if violation is not None:
            parsed.append(violation)
    return tuple(parsed)


def classify_and_parse_output(
    spec: StaticCheckSpec,
    result: CommandResult,
) -> StaticCheckOutcome:
    """Classify a static check CommandResult and parse structured violations."""
    if result.timed_out:
        tail = tail_text(_redact_output(result.stderr or result.stdout), MAX_STATIC_TAIL_LINES)
        return StaticCheckOutcome(
            spec.name, "timeout", result.duration_ms, result.exit_code, (), tail
        )
    if result.exit_code == 0:
        return StaticCheckOutcome(spec.name, "passed", result.duration_ms, 0)
    combined = _redact_output(_combine_output(result.stdout, result.stderr))
    tail = tail_text(combined, MAX_STATIC_TAIL_LINES)
    if result.exit_code not in spec.violation_exit_codes:
        return StaticCheckOutcome(
            spec.name, "infra_failure", result.duration_ms, result.exit_code, (), tail
        )
    violations = _parse_violations(spec.name, combined)
    if not violations:
        fallback_msg = tail or f"{spec.name} exited with code {result.exit_code}"
        violations = (StaticViolation(spec.name, None, None, None, "", fallback_msg),)
    return StaticCheckOutcome(
        spec.name, "violations", result.duration_ms, result.exit_code, violations, tail
    )


def _violation_signature(
    violation: StaticViolation,
    files: Mapping[str, str],
) -> tuple[str | None, str, str]:
    if violation.path and violation.line and violation.path in files:
        lines = files[violation.path].splitlines()
        if 1 <= violation.line <= len(lines):
            return (violation.path, violation.code, lines[violation.line - 1].strip())
    return (violation.path, violation.code, violation.message.strip())


def filter_pre_existing_violations(
    *,
    post_violations: Sequence[StaticViolation],
    base_violations: Sequence[StaticViolation],
    post_files: Mapping[str, str],
    base_files: Mapping[str, str],
) -> tuple[StaticViolation, ...]:
    """Filter out violations that already existed on the base ref."""
    base_counts = Counter(_violation_signature(v, base_files) for v in base_violations)
    kept: list[StaticViolation] = []
    for violation in post_violations:
        sig = _violation_signature(violation, post_files)
        if base_counts[sig] > 0:
            base_counts[sig] -= 1
            continue
        kept.append(violation)
    return tuple(kept)


def base_ref_cache_key(base_ref: str, content: str, check_name: str) -> str:
    """Compute a deterministic cache key scoped to base_ref, content SHA-256, and check."""
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    payload = f"{base_ref}\0{content_hash}\0{check_name}".encode()
    return hashlib.sha256(payload).hexdigest()
