"""Truthful workflow status when the engine cannot load a run.

A stored run whose definition or execution policy no longer matches
the engine's raises inside ``engine.workflow_run``. The view must say
so (``UNKNOWN``) instead of guessing ``RUNNING``: a terminal run
reported as running looks alive forever and poisons every consumer
that branches on status. The failure is logged once per
(run, exception type) because status is read on every request.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)

_SEEN_CAP = 1024
_seen: OrderedDict[tuple[str, str], None] = OrderedDict()


def engine_status(engine: Any, run: Any) -> str:
    """The engine's status for ``run``, or UNKNOWN when it raises."""
    try:
        return str(engine.workflow_run(run.id)["status"])
    except Exception as error:
        _log_once(run.id, error)
        return "UNKNOWN"


def waiting_fallthrough(status: str) -> tuple[str, list[str]]:
    """Waiting kind/actions when no specific wait matched.

    Only a run known to be RUNNING may claim a step in flight;
    UNKNOWN (engine cannot load the run) claims neither.
    """
    if status == "RUNNING":
        return "STEP_RUNNING", ["cancel"]
    return "NONE", []


def stalled_reason(run: Any, driver_info: dict[str, Any] | None) -> str:
    """Human-readable stalled reason, surfacing any recorded drive stop cause."""
    if getattr(run, "in_flight", None) is not None:
        return "Step in flight longer than the watchdog limit"
    info = driver_info or {}
    stop_reason = info.get("lastStopReason")
    error_type = info.get("lastErrorType")
    if stop_reason == "error" and error_type:
        return f"Drive stopped: error ({error_type})"
    if stop_reason:
        return f"Drive stopped: {stop_reason}"
    return "No drive is advancing this run"


def _extract_valid_argv(entry: Any) -> list[str] | None:
    argv = entry.get("argv") if isinstance(entry, Mapping) else entry
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(arg, str) and arg for arg in argv)
    ):
        return None
    return [str(arg) for arg in argv]


def valid_test_commands(raw: Any) -> list[list[str]]:
    """Normalize ``configuration.testCommands`` (argv list or dict form) to argv lists."""
    if not isinstance(raw, list) or not raw:
        return []
    commands: list[list[str]] = []
    for entry in raw:
        argv = _extract_valid_argv(entry)
        if argv is None:
            return []
        commands.append(argv)
    return commands


def _log_once(run_id: str, error: Exception) -> None:
    key = (run_id, type(error).__name__)
    if key in _seen:
        return
    _seen[key] = None
    while len(_seen) > _SEEN_CAP:
        _seen.popitem(last=False)
    logger.warning(
        "workflow status unavailable for run %s: %s: %s",
        run_id,
        type(error).__name__,
        error,
    )
