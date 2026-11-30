"""Shared CI status normalization and pre-flight helpers for hosting providers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from asf.agents._shared.security import redact_text
from asf.integrations.hosting.ports import HostingError, PipelineRef

__all__ = [
    "is_git_repository",
    "normalize_github_check_runs",
    "normalize_github_combined_status",
    "scrub_hosting_error",
]

_FAIL_CONCLUSIONS = frozenset({"failure", "timed_out", "action_required", "startup_failure"})
_PASS_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})


def scrub_hosting_error(error: HostingError, token: str | None) -> HostingError:
    """Return a non-retryable HostingError with any token occurrences scrubbed."""
    msg = redact_text(str(error))
    if token:
        msg = msg.replace(token, "[REDACTED]")
    return HostingError(msg, status=error.status, retryable=False)


def is_git_repository(path: Path | None) -> bool:
    """Return True when ``path`` is inside an existing git working tree."""
    if path is None or not path.is_dir():
        return False
    current = path.resolve()
    while True:
        if os.path.exists(current / ".git"):
            return True
        if current.parent == current:
            return False
        current = current.parent


def normalize_github_check_runs(ref: str, data: Any) -> PipelineRef | None:
    """Normalize a GitHub check-runs payload into a PipelineRef."""
    runs = data.get("check_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list) or not runs:
        return None
    if any(run.get("status") != "completed" for run in runs):
        return PipelineRef(id=f"check-runs:{ref}", status="RUNNING", url="")
    conclusions = {str(run.get("conclusion")) for run in runs}
    if conclusions <= _PASS_CONCLUSIONS:
        status = "PASS"
    elif conclusions & _FAIL_CONCLUSIONS:
        status = "FAIL"
    else:
        status = "UNKNOWN"
    return PipelineRef(id=f"check-runs:{ref}", status=status, url="")


def normalize_github_combined_status(ref: str, combined: Any) -> PipelineRef | None:
    """Normalize a GitHub combined commit status payload into a PipelineRef."""
    if not isinstance(combined, dict) or not combined.get("total_count"):
        return None
    status = {
        "success": "PASS",
        "pending": "RUNNING",
        "failure": "FAIL",
        "error": "FAIL",
    }.get(str(combined.get("state")), "UNKNOWN")
    return PipelineRef(
        id=f"status:{ref}",
        status=status,
        url=str(combined.get("target_url", "") or ""),
    )
