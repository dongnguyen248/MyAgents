"""Fix-loop diagnostics: no-progress detection, env-failure classification, and diff views."""

from __future__ import annotations

import difflib
import hashlib
import logging
import re
from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any

from asf.agents._shared.security import redact_text
from asf.contracts.models import AgentResult, Artifact
from asf.orchestrator.code_loop import FIX_STEP
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine.machine import apply
from asf.state_machine.triggers import Trigger

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator

logger = logging.getLogger(__name__)

_DIAGNOSTIC_TAIL_CHARS = 1500
_MAX_DIFF_LINES = 120
_MAX_DIFF_CHARS = 4000
_DIFF_CACHE_CAP = 128
_UNCHANGED_FAILURE_THRESHOLD = 2
_PYTEST_COLLECTION_ERROR_EXIT = 2
_TRUNCATED_OUTPUT_PREFIX = "[truncated earlier output]\n"
_TRUNCATED_DIFF_SUFFIX = "\n[truncated diff]"
_VALID_OPERATIONS = frozenset({"create", "modify", "delete"})

_DIFF_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()

_ENV_FAILURE_PATTERNS = (
    re.compile(r"command not found", re.IGNORECASE),
    re.compile(r"not recognized as an internal or external command", re.IGNORECASE),
    re.compile(r"ECONNREFUSED|connection refused|Can't connect to .* server", re.IGNORECASE),
    re.compile(
        r"Missing required environment variable|environment variable .* is not set", re.IGNORECASE
    ),
    re.compile(r"KeyError:\s*'ASF_[A-Z0-9_]+'", re.IGNORECASE),
    re.compile(r"PermissionError:\s*\[Errno", re.IGNORECASE),
    re.compile(r"wrong tree|imported from .*site-packages", re.IGNORECASE),
)

_PYTEST_FAIL_PATH_RE = re.compile(r"^(?:FAILED|ERROR)\s+([^\s:]+)", re.MULTILINE)
_PYTEST_FAILED_ID_RE = re.compile(r"^FAILED\s+([^\s]+::[^\s]+)", re.MULTILINE)
_PYTEST_COLLECT_ERR_RE = re.compile(r"^ERROR\s+collecting\s+([^\s]+)", re.MULTILINE)
_EXC_TYPE_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception))\b")
_PY_MODULE_NOT_FOUND_RE = re.compile(r"ModuleNotFoundError:\s+No module named\s+'([^']+)'")
_TRACEBACK_PATH_RE = re.compile(
    r'(?:File\s+"([^"]+)"|^([^\s:]+):\d+:\s+in\s+)',
    re.MULTILINE,
)


def _changes_list(artifact: Artifact | None) -> list[dict[str, Any]] | None:
    if artifact is None or not isinstance(artifact.content, dict):
        return None
    cs = artifact.content.get("changeSet")
    if not isinstance(cs, dict):
        return None
    changes = cs.get("changes")
    return changes if isinstance(changes, list) and changes else None


def _hash_change_entry(entry: Any) -> tuple[str, str, str] | None:
    if not isinstance(entry, dict):
        return None
    path = entry.get("path")
    op = entry.get("operation")
    if not isinstance(path, str) or not path.strip() or not isinstance(op, str):
        return None
    norm_op = op.strip().lower()
    if norm_op not in _VALID_OPERATIONS:
        return None
    if norm_op == "delete":
        return (path, norm_op, hashlib.sha256(b"").hexdigest())
    content = entry.get("content")
    if not isinstance(content, str):
        return None
    return (path, norm_op, hashlib.sha256(content.encode("utf-8")).hexdigest())


def changeset_fingerprint(artifact: Artifact | None) -> tuple[tuple[str, str, str], ...] | None:
    """Return sorted (path, operation, sha256_bytes) for valid CODE changesets, else None."""
    changes = _changes_list(artifact)
    if changes is None:
        return None
    items: list[tuple[str, str, str]] = []
    for entry in changes:
        hashed = _hash_change_entry(entry)
        if hashed is None:
            return None
        items.append(hashed)
    return tuple(sorted(items))


def is_identical_fix(previous_code: Artifact | None, new_code: Artifact | None) -> bool:
    """Return True when two valid CODE artifacts have identical byte-level changesets."""
    prev_fp = changeset_fingerprint(previous_code)
    new_fp = changeset_fingerprint(new_code)
    return prev_fp is not None and new_fp is not None and prev_fp == new_fp


def _artifacts_since_resume(run: WorkflowExecution) -> list[Artifact]:
    all_artifacts = list(run.artifact_history.values())
    for obs in reversed(run.observations):
        event = obs.event
        if event is None or event.event_type != "WORKFLOW_RESUMED":
            continue
        before_ids = event.metadata.get("beforeArtifactIds")
        if not isinstance(before_ids, list):
            return []
        excluded = {str(item) for item in before_ids}
        return [art for art in all_artifacts if art.id not in excluded]
    return all_artifacts


def _normalized_test_commands(raw: Any) -> tuple[tuple[str, ...], ...] | None:
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    cmds: list[tuple[str, ...]] = []
    for entry in raw:
        if not isinstance(entry, (list, tuple)) or not entry:
            return None
        if not all(isinstance(part, str) and part for part in entry):
            return None
        cmds.append(tuple(entry))
    return tuple(cmds)


def _provenance_key(
    artifact: Artifact,
) -> tuple[str, str, str, str, tuple[tuple[str, ...], ...]] | None:
    item_id = artifact.metadata.get("taskItemId")
    base_ref = artifact.metadata.get("baseRef")
    base_sha = artifact.metadata.get("baseCommitSha")
    snap_fp = artifact.metadata.get("baseSnapshotFingerprint")
    test_cmds = _normalized_test_commands(artifact.metadata.get("testCommands"))
    if (
        not isinstance(item_id, str)
        or not item_id.strip()
        or not isinstance(base_ref, str)
        or not base_ref.strip()
        or not isinstance(base_sha, str)
        or not base_sha.strip()
        or not isinstance(snap_fp, str)
        or not snap_fp.strip()
        or test_cmds is None
    ):
        return None
    return (item_id, base_ref, base_sha, snap_fp, test_cmds)


def has_repeated_changeset(run: WorkflowExecution, new_code: Artifact) -> bool:
    """True when new_code repeats a CODE of proven identical item, base, and test context."""
    new_fp = changeset_fingerprint(new_code)
    new_prov = _provenance_key(new_code)
    if new_fp is None or new_prov is None:
        return False
    for prior in _artifacts_since_resume(run):
        if prior.type != "CODE" or prior.id == new_code.id:
            continue
        if _provenance_key(prior) == new_prov and changeset_fingerprint(prior) == new_fp:
            return True
    return False


def _report_commands(report_artifact: Artifact | None) -> list[dict[str, Any]]:
    if report_artifact is None or not isinstance(report_artifact.content, dict):
        return []
    report = report_artifact.content.get("report")
    if not isinstance(report, dict):
        return []
    commands = report.get("commands")
    return [c for c in commands if isinstance(c, dict)] if isinstance(commands, list) else []


def _failing_commands(commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
    failing = [c for c in commands if c.get("exitCode") != 0]
    return failing or commands


def _combined_output(cmd: dict[str, Any]) -> str:
    stdout = str(cmd.get("stdout") or "")
    stderr = str(cmd.get("stderr") or "")
    return "\n".join(part for part in (stdout.strip(), stderr.strip()) if part)


def _is_pytest_argv(argv: Any) -> bool:
    if not isinstance(argv, (list, tuple)) or not argv:
        return False
    exe = str(argv[0]).replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if exe == "pytest":
        return True
    return exe in ("python", "python3", "py") and list(argv[1:3]) == ["-m", "pytest"]


def _extract_pytest_items(output: str) -> tuple[str, ...] | None:
    if not output or "[truncated" in output.lower():
        return None
    items: set[str] = set()
    for match in _PYTEST_FAILED_ID_RE.findall(output):
        items.add(f"FAILED:{match.replace('\\', '/')}")
    for target in _PYTEST_COLLECT_ERR_RE.findall(output):
        exc_match = _EXC_TYPE_RE.search(output)
        exc_type = exc_match.group(1) if exc_match else "CollectionError"
        items.add(f"ERROR:{target.replace('\\', '/')}:{exc_type}")
    return tuple(sorted(items)) if items else None


def failure_signature(
    report_artifact: Artifact | None,
) -> tuple[tuple[int | None, tuple[str, ...]], ...] | None:
    """Return normalized (exitCode, pytest failure items) or None when unknown/unreliable."""
    commands = _report_commands(report_artifact)
    if not commands:
        return None
    sigs: list[tuple[int | None, tuple[str, ...]]] = []
    for cmd in _failing_commands(commands):
        if not _is_pytest_argv(cmd.get("argv")):
            return None
        items = _extract_pytest_items(_combined_output(cmd))
        if items is None:
            return None
        raw_exit = cmd.get("exitCode")
        exit_code = raw_exit if isinstance(raw_exit, int) else None
        sigs.append((exit_code, items))
    return tuple(sigs) if sigs else None


def _current_item_id(run: WorkflowExecution) -> str | None:
    if run.task_order and 0 <= run.item_index < len(run.task_order):
        return run.task_order[run.item_index]
    return None


def _matches_item(artifact: Artifact, item_id: str | None) -> bool:
    if item_id is None:
        return True
    return artifact.metadata.get("taskItemId") in (None, item_id)


def previous_test_report(
    run: WorkflowExecution,
    *,
    exclude_id: str | None = None,
) -> Artifact | None:
    """Return the most recent prior TEST_REPORT for the current task item."""
    item_id = _current_item_id(run)
    for artifact in reversed(list(run.artifact_history.values())):
        if artifact.type != "TEST_REPORT" or artifact.id == exclude_id:
            continue
        if _matches_item(artifact, item_id):
            return artifact
    return None


def _post_resume_reports(
    run: WorkflowExecution,
    current_report: Artifact,
) -> list[Artifact]:
    item_id = _current_item_id(run)
    reports = [
        art
        for art in _artifacts_since_resume(run)
        if art.type == "TEST_REPORT" and _matches_item(art, item_id)
    ]
    if current_report.id not in {art.id for art in reports}:
        reports.append(current_report)
    return reports


def is_unchanged_test_failure(
    run: WorkflowExecution,
    current_report: Artifact | None,
    *,
    threshold: int = _UNCHANGED_FAILURE_THRESHOLD,
) -> bool:
    """True when at least `threshold` consecutive post-resume reports share one signature."""
    if run.state.revisions.get(FIX_STEP, 0) < 1 or current_report is None:
        return False
    curr_sig = failure_signature(current_report)
    if curr_sig is None:
        return False
    reports = _post_resume_reports(run, current_report)
    if len(reports) < threshold:
        return False
    return all(failure_signature(rep) == curr_sig for rep in reports[-threshold:])


def escalate_no_progress(
    engine: Orchestrator,
    run: WorkflowExecution,
    message: str,
) -> None:
    """Transition the run to ESCALATED with reason FIX_NO_PROGRESS."""
    safe_message = redact_text(message)
    run.state = apply(engine._graph, run.state, Trigger.ESCALATE)
    engine._event(
        run,
        "WORKFLOW_ESCALATED",
        safe_message,
        metadata={"reason": "FIX_NO_PROGRESS"},
    )


def _changed_paths(code_artifact: Artifact | None) -> list[str]:
    changes = _changes_list(code_artifact) or []
    return [str(c.get("path", "")) for c in changes if isinstance(c, dict) and c.get("path")]


def _is_cross_stack_unrelated(output: str, changed: list[str]) -> bool:
    failed_paths = _PYTEST_FAIL_PATH_RE.findall(output)
    if not changed or not failed_paths:
        return False
    all_backend_tests = all(p.startswith("tests/") for p in failed_paths)
    return all_backend_tests and all(p.startswith("apps/") for p in changed)


def _traceback_hits_changed(output: str, changed: list[str]) -> bool:
    if not changed:
        return False
    norm_changed = [c.replace("\\", "/").lstrip("./") for c in changed]
    for file_quoted, file_pytest in _TRACEBACK_PATH_RE.findall(output):
        raw_path = (file_quoted or file_pytest).replace("\\", "/")
        if any(raw_path == c or raw_path.endswith("/" + c) for c in norm_changed):
            return True
    return False


def _missing_external_module(
    cmd: dict[str, Any],
    output: str,
    changed: list[str],
) -> bool:
    if cmd.get("exitCode") != _PYTEST_COLLECTION_ERROR_EXIT:
        return False
    match = _PY_MODULE_NOT_FOUND_RE.search(output)
    if match is None:
        return False
    missing_mod = match.group(1).split(".")[0].lower()
    changed_parts = {part.lower() for p in changed for part in Path(p).with_suffix("").parts}
    if missing_mod in changed_parts:
        return False
    return not _traceback_hits_changed(output, changed)


_PYTEST_ASSERTION_RE = re.compile(r"\bAssertionError\b")
_SHELL_OR_COLLECTION_EXITS = frozenset({2, 126, 127})


def _is_env_pattern_match(cmd: dict[str, Any], output: str) -> bool:
    if (
        _PYTEST_ASSERTION_RE.search(output)
        and cmd.get("exitCode") not in _SHELL_OR_COLLECTION_EXITS
    ):
        return False
    return any(pat.search(output) for pat in _ENV_FAILURE_PATTERNS)


def classify_test_env_failure(
    report_artifact: Artifact | None,
    code_artifact: Artifact | None,
) -> tuple[bool, str]:
    """Detect environment/baseline failures that a code fix cannot resolve."""
    commands = _report_commands(report_artifact)
    changed = _changed_paths(code_artifact)
    for cmd in _failing_commands(commands):
        output = _combined_output(cmd)
        if (
            _is_env_pattern_match(cmd, output)
            or _missing_external_module(cmd, output, changed)
            or _is_cross_stack_unrelated(output, changed)
        ):
            argv = " ".join(str(a) for a in cmd.get("argv", []))
            tail = redact_text(output)[-_DIAGNOSTIC_TAIL_CHARS:]
            return True, f"Environment/baseline test failure in '{argv}': {tail}"
    return False, ""


def _latest_report_for_diagnostics(run: WorkflowExecution) -> Artifact | None:
    current = run.artifacts.get("TEST_REPORT")
    if current is not None:
        return current
    return previous_test_report(run)


def _bounded_tail(text: str) -> str:
    redacted = redact_text(text)
    if len(redacted) <= _DIAGNOSTIC_TAIL_CHARS:
        return redacted
    return f"{_TRUNCATED_OUTPUT_PREFIX}{redacted[-_DIAGNOSTIC_TAIL_CHARS:]}"


def _test_failure_entries(run: WorkflowExecution) -> list[dict[str, Any]]:
    report = _latest_report_for_diagnostics(run)
    entries: list[dict[str, Any]] = []
    for cmd in _failing_commands(_report_commands(report)):
        argv = cmd.get("argv")
        command_str = " ".join(str(a) for a in argv) if isinstance(argv, list) else ""
        entries.append(
            {
                "command": redact_text(command_str),
                "exitCode": cmd.get("exitCode"),
                "outputTail": _bounded_tail(_combined_output(cmd)),
            }
        )
    return entries


def _code_map(artifact: Artifact) -> dict[str, str]:
    changes = _changes_list(artifact) or []
    result: dict[str, str] = {}
    for entry in changes:
        if isinstance(entry, dict) and entry.get("path"):
            op = str(entry.get("operation") or "")
            body = "" if op == "delete" else str(entry.get("content") or "")
            result[str(entry["path"])] = body
    return result


def _compute_diff_entry(prev_art: Artifact, curr_art: Artifact) -> dict[str, Any]:
    prev_files = _code_map(prev_art)
    curr_files = _code_map(curr_art)
    diff_lines: list[str] = []
    for path in sorted(set(prev_files) | set(curr_files)):
        before = prev_files.get(path, "").splitlines(keepends=True)
        after = curr_files.get(path, "").splitlines(keepends=True)
        if before == after:
            continue
        diff_lines.extend(
            difflib.unified_diff(before, after, fromfile=f"a/{path}", tofile=f"b/{path}", n=2)
        )
    redacted_full = redact_text("".join(diff_lines))
    redacted_lines = redacted_full.splitlines(keepends=True)
    truncated = len(redacted_lines) > _MAX_DIFF_LINES or len(redacted_full) > _MAX_DIFF_CHARS
    bounded = "".join(redacted_lines[:_MAX_DIFF_LINES])[:_MAX_DIFF_CHARS]
    if truncated:
        bounded = f"{bounded}{_TRUNCATED_DIFF_SUFFIX}"
    return {
        "fromVersion": prev_art.version,
        "toVersion": curr_art.version,
        "summary": "Changes detected" if diff_lines else "No changes (identical to previous CODE)",
        "diff": bounded,
    }


def _diff_pair(prev_art: Artifact, curr_art: Artifact) -> dict[str, Any]:
    cache_key = (
        prev_art.id,
        prev_art.version,
        curr_art.id,
        curr_art.version,
        changeset_fingerprint(prev_art),
        changeset_fingerprint(curr_art),
    )
    cached = _DIFF_CACHE.get(cache_key)
    if cached is not None:
        _DIFF_CACHE.move_to_end(cache_key)
        return dict(cached)
    entry = _compute_diff_entry(prev_art, curr_art)
    _DIFF_CACHE[cache_key] = dict(entry)
    while len(_DIFF_CACHE) > _DIFF_CACHE_CAP:
        _DIFF_CACHE.popitem(last=False)
    return entry


def _code_diffs(run: WorkflowExecution) -> list[dict[str, Any]]:
    item_id = _current_item_id(run)
    codes = [
        art
        for art in run.artifact_history.values()
        if art.type == "CODE" and _matches_item(art, item_id)
    ]
    return [_diff_pair(codes[i - 1], codes[i]) for i in range(1, len(codes))]


def _suggested_actions(
    escalation_reason: str | None,
    failures: list[dict[str, Any]],
) -> list[str]:
    actions: list[str] = []
    if escalation_reason == "FIX_NO_PROGRESS":
        actions.append(
            "Fix made no progress (repeated CODE changeset). "
            "Provide specific guidance before resuming, or cancel and fix manually."
        )
    if any(f.get("exitCode") is not None for f in failures):
        actions.append(
            "Inspect the failing test command, exit code, and redacted output below "
            "to verify whether this is a code defect or environment/test-command issue."
        )
    actions.append(
        "Review the CODE diffs between fix attempts before resuming with a fresh budget."
    )
    return actions


def build_fix_diagnostics(
    run: WorkflowExecution,
    escalation_reason: str | None,
) -> dict[str, Any] | None:
    """Build redacted test failure, CODE diff, and action hints for ESCALATED views."""
    failures = _test_failure_entries(run)
    diffs = _code_diffs(run)
    if not failures and not diffs:
        return None
    return {
        "testFailures": failures,
        "codeDiffs": diffs,
        "suggestedActions": _suggested_actions(escalation_reason, failures),
    }


def stamp_code_provenance(run: WorkflowExecution, artifact: Artifact) -> None:
    """Attach authoritative project testCommands onto a produced CODE artifact."""
    project = run.context.get("project")
    test_cmds = project.get("testCommands") if isinstance(project, Mapping) else None
    if isinstance(test_cmds, list) and test_cmds:
        artifact.metadata["testCommands"] = deepcopy(test_cmds)
    else:
        artifact.metadata.pop("testCommands", None)


def handle_repeated_fix_changeset(
    engine: Orchestrator,
    run: WorkflowExecution,
    step_agent_type: str,
    result: AgentResult,
) -> bool:
    """Stamp CODE provenance and escalate FIX_NO_PROGRESS on a repeated changeset."""
    stamp_code_provenance(run, result.artifacts[0])
    if step_agent_type != "fix" or run.state.revisions.get(FIX_STEP, 0) <= 1:
        return False
    if not has_repeated_changeset(run, result.artifacts[0]):
        return False
    for artifact in result.artifacts:
        run.artifact_history[artifact.id] = artifact.model_copy(deep=True)
    run.feedback = []
    run.retry_attempts = 0
    escalate_no_progress(
        engine,
        run,
        "Fix repeated a previous CODE changeset — escalating (FIX_NO_PROGRESS)",
    )
    return True
