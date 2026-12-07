from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from asf.agents._shared.line_window import LineSliceOptions, format_numbered_window
from asf.agents._shared.paths import validate_relative_path
from asf.agents._shared.security import redact_text
from asf.common.constants.limits import (
    ERROR_WINDOW_AFTER,
    ERROR_WINDOW_BEFORE,
    MAX_ERROR_WINDOWS_PER_FIX,
    MAX_FIX_HISTORY_CHARS,
    MAX_FIX_HISTORY_SUMMARY_FILES,
)
from asf.contracts.models import AgentRequest, Artifact

_PYTEST_LOC_RE = re.compile(r'File "([^"]+)", line (\d+)')
_COLON_LOC_RE = re.compile(r"^([^\s:()]+):(\d+)(?::\d+)?:\s+", re.MULTILINE)
_TSC_LOC_RE = re.compile(r"^([^\s()]+)\((\d+),\d+\):\s+(?:error|warning)\s+TS\d+:", re.MULTILINE)
_MAX_PRIMARY_ERROR_CHARS: int = 180
_LOC_PAIR_LEN: int = 2


@dataclass(frozen=True)
class FixAttemptRecord:
    """Deterministic summary inputs for one failed fix attempt."""

    attempt: int
    modified_files: tuple[str, ...]
    failure_kind: str
    primary_error: str
    error_location: tuple[str, int] | None = None
    error_signature: str = ""
    repeated: bool = False


def _format_files_list(files: Sequence[str]) -> str:
    if not files:
        return "none"
    if len(files) <= MAX_FIX_HISTORY_SUMMARY_FILES:
        return ", ".join(files)
    shown = ", ".join(files[:MAX_FIX_HISTORY_SUMMARY_FILES])
    extra = len(files) - MAX_FIX_HISTORY_SUMMARY_FILES
    return f"{shown}, +{extra} more"


def summarize_attempt(attempt: FixAttemptRecord) -> str:
    """Render a deterministic 1-line redacted summary for a prior fix attempt."""
    files_str = _format_files_list(attempt.modified_files)
    loc = (
        f" at {attempt.error_location[0]}:{attempt.error_location[1]}"
        if attempt.error_location is not None
        else ""
    )
    clean_err = " ".join(attempt.primary_error.split())[:_MAX_PRIMARY_ERROR_CHARS]
    repeat_note = (
        " [REPEATED ERROR — previous approach was ineffective]" if attempt.repeated else ""
    )
    raw = (
        f"Attempt {attempt.attempt}: modified [{files_str}] -> "
        f"FAILED {attempt.failure_kind} ({clean_err}{loc}){repeat_note}"
    )
    return redact_text(raw)


def _pack_newest_entries(rendered: list[str], max_chars: int) -> list[str]:
    kept: list[str] = []
    for idx in range(len(rendered) - 1, -1, -1):
        omitted = idx
        candidate = [rendered[idx], *kept]
        note = f"... ({omitted} earlier attempt(s) omitted)" if omitted > 0 else ""
        full = [note, *candidate] if note else candidate
        if len("\n".join(full)) <= max_chars:
            kept = candidate
        else:
            break
    return kept


def compact_history(
    attempts: Sequence[FixAttemptRecord | str],
    max_chars: int = MAX_FIX_HISTORY_CHARS,
) -> tuple[str, ...]:
    """Keep newest attempt summaries within max_chars, omitting oldest with a note."""
    if not attempts or max_chars <= 0:
        return ()
    rendered = [item if isinstance(item, str) else summarize_attempt(item) for item in attempts]
    if len("\n".join(rendered)) <= max_chars:
        return tuple(rendered)
    kept = _pack_newest_entries(rendered, max_chars)
    omitted_final = len(rendered) - len(kept)
    if omitted_final <= 0:
        return tuple(kept)
    note = f"... ({omitted_final} earlier attempt(s) omitted)"
    result = [note, *kept]
    if len("\n".join(result)) > max_chars:
        return (note[:max_chars],)
    return tuple(result)


def _extract_locations_from_text(text: str) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for regex in (_PYTEST_LOC_RE, _COLON_LOC_RE, _TSC_LOC_RE):
        for match in regex.finditer(text):
            path = match.group(1).replace("\\", "/")
            line = int(match.group(2))
            if line >= 1:
                found.append((path, line))
    return found


def _entry_location(entry: object) -> tuple[str, int] | None:
    if not isinstance(entry, Mapping) or not isinstance(entry.get("path"), str):
        return None
    line = entry.get("line")
    if isinstance(line, int) and not isinstance(line, bool) and line >= 1:
        return (entry["path"].replace("\\", "/"), line)
    return None


def _syntax_locations(artifact: Artifact) -> list[tuple[str, int]]:
    syntax_meta = artifact.metadata.get("syntaxGate")
    if not isinstance(syntax_meta, Mapping):
        return []
    locs = (_entry_location(d) for d in syntax_meta.get("diagnostics") or ())
    return [loc for loc in locs if loc is not None]


def _review_locations(artifact: Artifact) -> list[tuple[str, int]]:
    content = artifact.content if isinstance(artifact.content, Mapping) else {}
    if artifact.type != "CODE_REVIEW" or not isinstance(content.get("review"), Mapping):
        return []
    locs = (_entry_location(f) for f in content["review"].get("findings") or ())
    return [loc for loc in locs if loc is not None]


def _test_report_locations(artifact: Artifact) -> list[tuple[str, int]]:
    content = artifact.content if isinstance(artifact.content, Mapping) else {}
    if artifact.type != "TEST_REPORT" or not isinstance(content.get("report"), Mapping):
        return []
    found: list[tuple[str, int]] = []
    for cmd in content["report"].get("commands") or ():
        if isinstance(cmd, Mapping):
            out = f"{cmd.get('stdout') or ''}\n{cmd.get('stderr') or ''}"
            found.extend(_extract_locations_from_text(out))
    return found


def _locations_from_artifact(artifact: Artifact) -> list[tuple[str, int]]:
    return [
        *_syntax_locations(artifact),
        *_review_locations(artifact),
        *_test_report_locations(artifact),
    ]


def extract_error_locations(
    artifacts: Sequence[Artifact],
    previous_error: str | None = None,
) -> tuple[tuple[str, int], ...]:
    """Extract deduplicated (path, line) pairs from artifacts and previous_error."""
    raw: list[tuple[str, int]] = []
    for artifact in artifacts:
        raw.extend(_locations_from_artifact(artifact))
    if previous_error:
        raw.extend(_extract_locations_from_text(previous_error))
    deduped: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for loc in raw:
        if loc not in seen:
            seen.add(loc)
            deduped.append(loc)
        if len(deduped) >= MAX_ERROR_WINDOWS_PER_FIX:
            break
    return tuple(deduped)


def build_error_windows(
    locations: Sequence[tuple[str, int]],
    files: Mapping[str, str],
) -> dict[str, str]:
    """Build redacted, numbered read-only error context windows for valid workspace paths."""
    windows: dict[str, str] = {}
    opts = LineSliceOptions(before=ERROR_WINDOW_BEFORE, after=ERROR_WINDOW_AFTER)
    for path, line in locations[:MAX_ERROR_WINDOWS_PER_FIX]:
        norm = path.replace("\\", "/")
        if validate_relative_path(norm) or norm not in files:
            continue
        key = f"{norm}:{line}"
        if key in windows:
            continue
        windows[key] = format_numbered_window(norm, files[norm], line, opts).rendered
    return windows


def _parse_location_pair(raw_loc: Any) -> tuple[str, int] | None:
    if (
        isinstance(raw_loc, Sequence)
        and len(raw_loc) == _LOC_PAIR_LEN
        and isinstance(raw_loc[0], str)
        and isinstance(raw_loc[1], int)
    ):
        return (raw_loc[0], raw_loc[1])
    return None


def validate_attempt_history_input(raw: Any) -> str | None:
    """Return an error message if raw attemptHistory input is malformed, else None."""
    if raw is None:
        return None
    if not isinstance(raw, list) or any(not isinstance(item, Mapping) for item in raw):
        return "attemptHistory must be a list of attempt objects"
    return None


def _record_from_dict(raw: Mapping[str, Any]) -> FixAttemptRecord:
    raw_files = raw.get("modified_files")
    files = tuple(str(f) for f in raw_files) if isinstance(raw_files, Sequence) else ()
    return FixAttemptRecord(
        attempt=int(raw.get("attempt") or 1),
        modified_files=files,
        failure_kind=str(raw.get("failure_kind") or "failure"),
        primary_error=str(raw.get("primary_error") or ""),
        error_location=_parse_location_pair(raw.get("error_location")),
        error_signature=str(raw.get("error_signature") or ""),
        repeated=bool(raw.get("repeated", False)),
    )


def build_fix_history_from_input(raw_history: Any) -> tuple[tuple[str, ...], int]:
    """Convert raw attemptHistory input into compacted summaries and raw char count."""
    if not isinstance(raw_history, list) or not raw_history:
        return (), 0
    records = [_record_from_dict(item) for item in raw_history if isinstance(item, Mapping)]
    if not records:
        return (), 0
    raw_chars = sum(len(summarize_attempt(r)) for r in records)
    return compact_history(records), raw_chars


def history_and_windows(
    request: AgentRequest,
    existing_files: Mapping[str, str],
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Build compacted attempt history and numbered error windows for a FixAgent request."""
    compacted, _ = build_fix_history_from_input(request.input.get("attemptHistory"))
    prev_err = request.input.get("previousFixError")
    err_str = prev_err if isinstance(prev_err, str) else None
    locations = extract_error_locations(request.artifacts, err_str)
    return compacted, build_error_windows(locations, existing_files)


def metrics_from_fix_request(
    user_content: str,
    raw_history: Any,
) -> dict[str, int]:
    """Compute counts-only FixAgent prompt size metrics before and after compaction."""
    from asf.agents.fix.prompts import compute_fix_prompt_metrics

    compacted, raw_chars = build_fix_history_from_input(raw_history)
    payload = json.loads(user_content)
    return compute_fix_prompt_metrics(
        payload if isinstance(payload, dict) else {},
        raw_history_chars=raw_chars,
        compacted_rounds=len(compacted),
    )
