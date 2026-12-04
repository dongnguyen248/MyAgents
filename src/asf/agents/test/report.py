from __future__ import annotations

import re
from typing import Any

from asf.agents._shared import security
from asf.agents.test.selection import SelectionResult
from asf.agents.test.stages import extract_failed_nodes, is_pytest_argv
from asf.tools.ports import CommandResult, CommandSpec, SandboxResult

#: pytest's exit code for "the run happened, nothing was collected".
PYTEST_NO_TESTS_EXIT_CODE = 5

_LAST_TEST_RE = re.compile(r"([^\s:]+::[^\s]+)")


def _redact(text: str) -> str:
    return security.redact_text(text)


def _output(text: str, limit: int) -> str:
    return _redact(text).encode("utf-8", errors="replace")[:limit].decode("utf-8", errors="ignore")


def _last_running_test(stdout: str, stderr: str) -> str | None:
    combined = f"{stdout}\n{stderr}"
    matches = _LAST_TEST_RE.findall(combined)
    return _redact(matches[-1]) if matches else None


def build_report(
    commands: tuple[CommandSpec, ...],
    result: SandboxResult,
    *,
    stage: str | tuple[str, bool] = "gate",
    selection: SelectionResult | None = None,
) -> dict[str, Any]:
    """Assemble the structured test-run report dictionary."""
    stage_name, has_full_stage = stage if isinstance(stage, tuple) else (stage, True)
    outcomes = [
        _command_outcome(spec, item) for spec, item in zip(commands, result.commands, strict=True)
    ]
    verdict, summary = _report_summary(result, outcomes)
    relabels = [
        {"path": r.path, "fromOperation": r.from_operation, "toOperation": r.to_operation}
        for r in result.relabels
    ]
    report: dict[str, Any] = {
        "commands": [
            _command_report(spec, item)
            for spec, item in zip(commands, result.commands, strict=True)
        ],
        "relabels": relabels,
        "verdict": verdict,
        "summary": summary,
    }
    _attach_report_metadata(report, stage_name, selection, has_full_stage=has_full_stage)
    _attach_report_extras(report, commands, result, outcomes)
    return report


def _attach_report_metadata(
    report: dict[str, Any],
    stage: str,
    selection: SelectionResult | None,
    *,
    has_full_stage: bool = True,
) -> None:
    if stage != "gate":
        report["stage"] = stage
    if selection is not None and selection.mode == "scoped":
        report["selection"] = "scoped"
        report["selectionReasons"] = list(selection.reasons)
        report["selectedFiles"] = list(selection.selected_files)
        if not has_full_stage:
            report["scopedWithoutFull"] = True
            report["warnings"] = [
                "Scoped test selection ran without a configured 'full' stage; "
                "add a 'full' stage command to prevent false passes."
            ]


def _attach_report_extras(
    report: dict[str, Any],
    commands: tuple[CommandSpec, ...],
    result: SandboxResult,
    outcomes: list[str],
) -> None:
    if report["verdict"] == "FAIL":
        failed_nodes = extract_failed_nodes(result)
        if failed_nodes:
            report["failedNodes"] = failed_nodes
    if report["verdict"] == "TIMEOUT":
        _attach_timeout_details(report, commands, result, outcomes)


def _attach_timeout_details(
    report: dict[str, Any],
    commands: tuple[CommandSpec, ...],
    result: SandboxResult,
    outcomes: list[str],
) -> None:
    timed_out_idx = outcomes.index("TIMEOUT")
    timed_spec = commands[timed_out_idx]
    timed_item = result.commands[timed_out_idx]
    report["timedOutCommand"] = " ".join(_redact(arg) for arg in timed_spec.argv)
    report["timeoutSeconds"] = timed_spec.timeout_seconds
    report["durationMs"] = timed_item.duration_ms
    report["skippedCommands"] = [
        " ".join(_redact(arg) for arg in spec.argv)
        for spec, item in zip(commands, result.commands, strict=True)
        if item.skipped
    ]
    last_test = _last_running_test(timed_item.stdout, timed_item.stderr)
    if last_test is not None:
        report["lastRunningTest"] = last_test


def _is_pytest_command(argv: tuple[str, ...]) -> bool:
    return is_pytest_argv(argv)


def _command_outcome(spec: CommandSpec, item: CommandResult) -> str:
    """One executed command's outcome: PASS, NO_TESTS, TIMEOUT, SKIPPED or FAIL."""
    if item.skipped:
        return "SKIPPED"
    if item.timed_out or item.duration_ms > spec.timeout_seconds * 1000:
        return "TIMEOUT"
    if item.exit_code == 0:
        return "PASS"
    if item.exit_code == PYTEST_NO_TESTS_EXIT_CODE and _is_pytest_command(spec.argv):
        return "NO_TESTS"
    return "FAIL"


def _report_summary(result: SandboxResult, outcomes: list[str]) -> tuple[str, str]:
    executed = [
        outcome for item, outcome in zip(result.commands, outcomes, strict=True) if not item.skipped
    ]
    skipped_count = len(result.commands) - len(executed)
    passed = executed.count("PASS")
    if "TIMEOUT" in executed:
        verdict = "TIMEOUT"
    elif "FAIL" in executed:
        verdict = "FAIL"
    elif "NO_TESTS" in executed:
        verdict = "NO_TESTS"
    else:
        verdict = "PASS"
    summary = f"{verdict}: {passed}/{len(executed)} commands passed"
    if skipped_count:
        summary += f" ({skipped_count} skipped)"
    return verdict, summary


def _command_report(spec: CommandSpec, item: CommandResult) -> dict[str, Any]:
    argv = [_redact(arg) for arg in spec.argv]
    if item.skipped:
        return {
            "argv": argv,
            "exitCode": None,
            "stdout": "",
            "stderr": "",
            "durationMs": 0,
            "skipped": True,
        }
    entry: dict[str, Any] = {
        "argv": argv,
        "exitCode": item.exit_code,
        "stdout": _output(item.stdout, spec.output_limit_bytes),
        "stderr": _output(item.stderr, spec.output_limit_bytes),
        "durationMs": item.duration_ms,
    }
    if item.timed_out or item.duration_ms > spec.timeout_seconds * 1000:
        entry["timedOut"] = True
        entry["timeoutSeconds"] = spec.timeout_seconds
    return entry
