from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from asf.contracts.models import Artifact
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_diagnostics import _changes_list, failure_signature


def _review_rejection(
    art: Artifact, content: Mapping[str, Any]
) -> tuple[str, str, list[Any] | None, str]:
    kind = "static_gate" if art.created_by == "static-gate" else "review"
    findings = content["review"].get("findings") or []
    if findings and isinstance(findings[0], Mapping):
        first = findings[0]
        desc = str(first.get("description") or "changes requested")
        path, line = first.get("path"), first.get("line")
        loc = [path, line] if isinstance(path, str) and isinstance(line, int) else None
        return kind, desc, loc, f"{kind}:{loc}:{desc[:80]}"
    return kind, "changes requested", None, f"{kind}:none"


def _rejection_from_artifact(art: Artifact) -> tuple[str, str, list[Any] | None, str] | None:
    content = art.content if isinstance(art.content, Mapping) else {}
    if art.type == "CODE_REVIEW" and isinstance(content.get("review"), Mapping):
        return _review_rejection(art, content)
    if art.type == "TEST_REPORT" and isinstance(content.get("report"), Mapping):
        summary = str(content["report"].get("summary") or "tests failed")
        sig = str(failure_signature(art) or summary[:80])
        return "test_failure", summary, None, sig
    return None


def _rejection_info_for_code(
    run: WorkflowExecution,
    code_art: Artifact,
) -> tuple[str, str, list[Any] | None, str]:
    code_id, code_ver = code_art.id, code_art.version
    for art in reversed(list(run.artifact_history.values())):
        if (
            art.metadata.get("codeArtifactId") != code_id
            or art.metadata.get("codeVersion") != code_ver
        ):
            continue
        matched = _rejection_from_artifact(art)
        if matched is not None:
            return matched
    return "fix_attempt", "superseded by newer fix", None, ""


def _one_attempt_record(
    idx: int,
    code_art: Artifact,
    run: WorkflowExecution,
    prev_sig: str,
) -> tuple[dict[str, Any], str]:
    changes = _changes_list(code_art) or []
    files = [str(c.get("path")) for c in changes if isinstance(c, Mapping) and c.get("path")]
    kind, err, loc, sig = _rejection_info_for_code(run, code_art)
    repeated = bool(sig and sig == prev_sig)
    record = {
        "attempt": idx,
        "modified_files": files,
        "failure_kind": kind,
        "primary_error": err,
        "error_location": loc,
        "error_signature": sig,
        "repeated": repeated,
    }
    return record, sig


def _attempt_extras_by_code_id(run: WorkflowExecution) -> dict[str, Mapping[str, Any]]:
    raw = run.context.get("_fixAttempts")
    if not isinstance(raw, list):
        return {}
    by_id: dict[str, Mapping[str, Any]] = {}
    for entry in raw:
        if isinstance(entry, Mapping):
            cid = str(entry.get("code_artifact_id") or "").strip()
            if cid:
                by_id[cid] = entry
    return by_id


_EXTRA_FIELDS = (
    "outcome",
    "analysis_summary",
    "rollback_note",
    "triage_class",
    "passed_after",
    "failed_after",
)


def _merge_extra(record: dict[str, Any], extra: Mapping[str, Any] | None) -> None:
    if extra is None:
        return
    for field in _EXTRA_FIELDS:
        if field in extra and extra[field] not in (None, ""):
            record[field] = extra[field]


def build_attempt_history_records(run: WorkflowExecution) -> list[dict[str, Any]]:
    """Build deterministic attempt summary records for all CODE artifacts older than current."""
    current_code = run.artifacts.get("CODE")
    older_codes = [
        art
        for art in run.artifact_history.values()
        if art.type == "CODE" and (current_code is None or art.id != current_code.id)
    ]
    extras = _attempt_extras_by_code_id(run)
    records: list[dict[str, Any]] = []
    prev_sig = ""
    for idx, code_art in enumerate(older_codes, start=1):
        record, prev_sig = _one_attempt_record(idx, code_art, run, prev_sig)
        _merge_extra(record, extras.get(code_art.id))
        records.append(record)
    return records


def prepare_fix_step_inputs(
    run: WorkflowExecution,
    agent_id: str,
    inputs: dict[str, Any],
) -> None:
    """Attach previousFixError, fixAttempt, guidance, rollbackNote, and attemptHistory."""
    from asf.orchestrator.code_loop import FIX_STEP

    latest_fix = next((r for r in reversed(run.results) if r.agent_id == agent_id), None)
    if latest_fix is not None and latest_fix.status != "SUCCESS" and latest_fix.errors:
        error = latest_fix.errors[0]
        summary = f"{error.code}: {error.message}"
        if error.details:
            summary += " — " + json.dumps(error.details, default=str)[:500]
        inputs["previousFixError"] = summary
    history = build_attempt_history_records(run)
    if history:
        inputs["attemptHistory"] = history
    inputs["fixAttempt"] = max(1, int(run.state.revisions.get(FIX_STEP, 1)))
    if rollback := run.context.get("_lastRollbackNote"):
        inputs["rollbackNote"] = str(rollback)
    if guidance := run.context.get("_operatorGuidance"):
        inputs["operatorGuidance"] = str(guidance)
