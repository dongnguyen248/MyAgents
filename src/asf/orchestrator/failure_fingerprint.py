"""Normalized multi-runner test failure fingerprinting."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from asf.contracts.models import Artifact

__all__ = [
    "FAILURE_STAGE_ORDER",
    "FailureFingerprint",
    "failure_fingerprint",
    "normalize_test_output",
]

FAILURE_STAGE_ORDER: dict[str, int] = {
    "compile_or_collect": 1,
    "lint_or_type": 2,
    "unit_assertion": 3,
    "integration": 4,
    "unknown": 0,
}

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_ISO_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_TIME_RE = re.compile(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_HEX_ADDR_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
_DURATION_RE = re.compile(
    r"\b(?:in\s+\d+(?:\.\d+)?s|\d+(?:\.\d+)?\s*ms|duration_ms:\s*\d+(?:\.\d+)?)\b",
    re.I,
)
_WIN_ABS_RE = re.compile(r"[A-Za-z]:\\(?:[^\s:\"']+\\)*")
_POSIX_TMP_RE = re.compile(r"/(?:tmp|var|home|Users|private)/[^\s:\"']+/")
_LINE_NOISE_RE = re.compile(r"(?:,\s*line\s+\d+|:\d+(?::\d+)?)")

_PYTEST_FAILED_RE = re.compile(r"^FAILED\s+([^\s]+::[^\s]+)(?:\s*-\s*(.+))?$", re.M)
_PYTEST_COLLECT_RE = re.compile(r"^ERROR\s+(?:collecting\s+)?([^\s]+)(?:\s*-\s*(.+))?$", re.M)
_PYTEST_PASSED_ONLY_RE = re.compile(r"(\d+)\s+passed\b", re.I)
_PYTEST_FAILED_ONLY_RE = re.compile(r"(\d+)\s+failed\b", re.I)

_NODE_NOT_OK_RE = re.compile(r"^not ok \d+\s*-\s*(.+)$", re.M)
_NODE_PASS_RE = re.compile(r"^#\s*pass\s+(\d+)", re.M)
_NODE_FAIL_RE = re.compile(r"^#\s*fail\s+(\d+)", re.M)

_VITEST_FAIL_RE = re.compile(r"^(?:FAIL|×|✕)\s+(.+)$", re.M)
_JEST_COUNTS_RE = re.compile(
    r"Tests:\s*(?:(\d+)\s+failed,\s*)?(?:(\d+)\s+passed,\s*)?\d+\s+total", re.I
)

_TSC_ERR_RE = re.compile(r"^([^\s()]+)\(\d+,\d+\):\s+error\s+(TS\d+):\s*(.+)$", re.M)
_ESLINT_ERR_RE = re.compile(r"^\s*\d+:\d+\s+error\s+(.+?)\s{2,}([\w@/-]+)\s*$", re.M)
_ESLINT_FILE_RE = re.compile(r"^([^\s].*\.(?:ts|tsx|js|jsx|mjs|cjs))$", re.M)
_EXC_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception))\b")


@dataclass(frozen=True)
class FailureFingerprint:
    fingerprint: str
    passed_count: int | None
    failed_count: int | None
    failing_tests: tuple[str, ...]
    failure_stage: str
    runner: str
    is_fallback: bool = False


@dataclass(frozen=True)
class _ParsedCmd:
    runner: str
    items: list[str]
    failing: list[str]
    passed: int | None
    failed: int | None
    stage: str


def normalize_test_output(text: str) -> str:
    """Strip ANSI codes, timestamps, durations, absolute paths, UUIDs, and line noise."""
    cleaned = _ANSI_RE.sub("", text.replace("\r\n", "\n"))
    cleaned = _ISO_TS_RE.sub("<TS>", cleaned)
    cleaned = _TIME_RE.sub("<TIME>", cleaned)
    cleaned = _UUID_RE.sub("<UUID>", cleaned)
    cleaned = _HEX_ADDR_RE.sub("<HEX>", cleaned)
    cleaned = _DURATION_RE.sub("<DUR>", cleaned)
    cleaned = _WIN_ABS_RE.sub("", cleaned)
    cleaned = _POSIX_TMP_RE.sub("", cleaned)
    cleaned = _LINE_NOISE_RE.sub("", cleaned)
    return "\n".join(line.strip() for line in cleaned.splitlines() if line.strip())


def _hash_items(items: list[str]) -> str:
    joined = "\n".join(sorted(set(items)))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


_RUNNER_KEYWORDS = (
    ("pytest", "pytest"),
    ("vitest", "vitest"),
    ("jest", "jest"),
    ("tsc", "tsc"),
    ("typecheck", "tsc"),
    ("eslint", "eslint"),
    ("lint", "eslint"),
)


def _normalize_tokens(argv: Any) -> list[str]:
    if not isinstance(argv, (list, tuple)):
        return []
    return [str(a).replace("\\", "/").lower() for a in argv]


def _detect_runner(argv: Any, output: str) -> str:
    tokens = _normalize_tokens(argv)
    cmd_str = " ".join(tokens)
    for needle, name in _RUNNER_KEYWORDS:
        if needle in cmd_str:
            return name
    if "--test" in tokens and ("node" in cmd_str or "node.exe" in cmd_str):
        return "node_test"
    if _TSC_ERR_RE.search(output):
        return "tsc"
    if _NODE_NOT_OK_RE.search(output) and "# pass" in output:
        return "node_test"
    return "unknown"


def _parse_pytest(output: str) -> _ParsedCmd:
    items: list[str] = []
    failing: list[str] = []
    stage = "unit_assertion"
    for target, detail in _PYTEST_COLLECT_RE.findall(output):
        norm_t = target.replace("\\", "/")
        exc = _EXC_RE.findall(detail)
        items.append(f"collect:{norm_t}:{exc[-1] if exc else 'CollectionError'}")
        failing.append(norm_t)
        stage = "compile_or_collect"
    for test_id, detail in _PYTEST_FAILED_RE.findall(output):
        norm_id = test_id.replace("\\", "/")
        exc = _EXC_RE.findall(detail)
        items.append(f"fail:{norm_id}:{exc[-1] if exc else 'AssertionError'}")
        failing.append(norm_id)
        if "integration" in norm_id.lower() and stage != "compile_or_collect":
            stage = "integration"
    passed = int(m.group(1)) if (m := _PYTEST_PASSED_ONLY_RE.search(output)) else None
    failed = (
        int(m.group(1)) if (m := _PYTEST_FAILED_ONLY_RE.search(output)) else (len(failing) or None)
    )
    return _ParsedCmd("pytest", items, failing, passed, failed, stage)


def _parse_node_test(output: str) -> _ParsedCmd:
    failing = [name.strip() for name in _NODE_NOT_OK_RE.findall(output)]
    items = [f"node:{normalize_test_output(name)}" for name in failing]
    passed = int(m.group(1)) if (m := _NODE_PASS_RE.search(output)) else None
    failed = int(m.group(1)) if (m := _NODE_FAIL_RE.search(output)) else (len(failing) or None)
    return _ParsedCmd("node_test", items, failing, passed, failed, "unit_assertion")


def _parse_vitest_jest(output: str, runner: str) -> _ParsedCmd:
    failing = [normalize_test_output(line) for line in _VITEST_FAIL_RE.findall(output)]
    items = [f"{runner}:{name}" for name in failing]
    passed: int | None = None
    failed: int | None = len(failing) or None
    if m := _JEST_COUNTS_RE.search(output):
        failed = int(m.group(1)) if m.group(1) else failed
        passed = int(m.group(2)) if m.group(2) else passed
    return _ParsedCmd(runner, items, failing, passed, failed, "unit_assertion")


def _parse_tsc(output: str) -> _ParsedCmd:
    items: list[str] = []
    failing: list[str] = []
    for path, code, msg in _TSC_ERR_RE.findall(output):
        norm_p = path.replace("\\", "/")
        items.append(f"tsc:{norm_p}:{code}:{normalize_test_output(msg)[:80]}")
        failing.append(f"{norm_p}:{code}")
    return _ParsedCmd("tsc", items, failing, None, (len(items) or None), "lint_or_type")


def _parse_eslint(output: str) -> _ParsedCmd:
    items: list[str] = []
    failing: list[str] = []
    current_file = ""
    for line in output.splitlines():
        if m_file := _ESLINT_FILE_RE.match(line.strip()):
            current_file = m_file.group(1).replace("\\", "/")
            continue
        if m_err := _ESLINT_ERR_RE.match(line):
            rule = m_err.group(2)
            items.append(f"eslint:{current_file}:{rule}")
            failing.append(f"{current_file}:{rule}" if current_file else rule)
    return _ParsedCmd("eslint", items, failing, None, (len(items) or None), "lint_or_type")


def _parse_command(cmd: Mapping[str, Any]) -> tuple[_ParsedCmd, str]:
    stdout = str(cmd.get("stdout") or "")
    stderr = str(cmd.get("stderr") or "")
    raw_output = "\n".join(part for part in (stdout.strip(), stderr.strip()) if part)
    output = _ANSI_RE.sub("", raw_output.replace("\r\n", "\n"))
    norm_blob = normalize_test_output(output)
    runner = _detect_runner(cmd.get("argv"), output)
    if runner == "pytest":
        return _parse_pytest(output), norm_blob
    if runner == "node_test":
        return _parse_node_test(output), norm_blob
    if runner in ("vitest", "jest"):
        return _parse_vitest_jest(output, runner), norm_blob
    if runner == "tsc":
        return _parse_tsc(output), norm_blob
    if runner == "eslint":
        return _parse_eslint(output), norm_blob
    return _ParsedCmd("unknown", [], [], None, None, "unknown"), norm_blob


def _failing_commands(
    report_artifact: Artifact | None,
) -> tuple[Mapping[str, Any], list[Mapping[str, Any]]]:
    content = report_artifact.content if report_artifact else None
    content_map: Mapping[str, Any] = content if isinstance(content, Mapping) else {}
    raw_report = content_map.get("report")
    report: Mapping[str, Any] = raw_report if isinstance(raw_report, Mapping) else {}
    raw_cmds = report.get("commands")
    cmds = [c for c in raw_cmds if isinstance(c, Mapping)] if isinstance(raw_cmds, list) else []
    failing = [c for c in cmds if c.get("exitCode") != 0]
    return report, (failing or cmds)


def _add_opt(acc: int | None, val: int | None) -> int | None:
    if val is None:
        return acc
    return (acc or 0) + val


def _aggregate_parsed(failing_cmds: list[Mapping[str, Any]]) -> FailureFingerprint:
    all_items: list[str] = []
    all_failing: list[str] = []
    raw_blobs: list[str] = []
    runners: list[str] = []
    passed_sum: int | None = None
    failed_sum: int | None = None
    best_stage = "unknown"
    for cmd in failing_cmds:
        parsed, blob = _parse_command(cmd)
        runners.append(parsed.runner)
        all_items.extend(parsed.items)
        all_failing.extend(parsed.failing)
        raw_blobs.append(blob)
        passed_sum = _add_opt(passed_sum, parsed.passed)
        failed_sum = _add_opt(failed_sum, parsed.failed)
        if FAILURE_STAGE_ORDER.get(parsed.stage, 0) > FAILURE_STAGE_ORDER.get(best_stage, 0):
            best_stage = parsed.stage
    is_fallback = not all_items
    return FailureFingerprint(
        fingerprint=_hash_items(raw_blobs if is_fallback else all_items),
        passed_count=passed_sum,
        failed_count=None if is_fallback else failed_sum,
        failing_tests=tuple(dict.fromkeys(all_failing)),
        failure_stage=best_stage,
        runner=runners[0] if len(set(runners)) == 1 else "mixed",
        is_fallback=is_fallback,
    )


def failure_fingerprint(report_artifact: Artifact | None) -> FailureFingerprint:
    """Compute normalized failure fingerprint and counts across supported test/lint runners."""
    report, failing_cmds = _failing_commands(report_artifact)
    if not failing_cmds:
        summary = normalize_test_output(str(report.get("summary") or "no_commands"))
        return FailureFingerprint(
            _hash_items([summary]), None, None, (), "unknown", "unknown", True
        )
    return _aggregate_parsed(failing_cmds)
