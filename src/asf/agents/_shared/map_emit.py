"""Live map reporting for agent executions: start, end, rejection pulses.

Display-only: pulses go through the ambient tap (asf.models.map_tap)
with ``emit_safely``, so a broken or slow map can never change an
agent's result. Start and end timestamps come from the agent's own
runtime clock - the same clock that stamps the execution's lifecycle
events - never from a wall clock read inside the agents package. A
rejection pulse is stamped from the ambient map call context (the
execution start plus the model time already spent), so it sorts after
the model call that produced the rejected output.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from asf.contracts.map_events import MapEvent, MapPhase, MapStatus, clean_label
from asf.contracts.models import AgentRequest, AgentResult
from asf.models.map_tap import current_map_context, default_map_tap, emit_safely

__all__ = [
    "TASK_STRUCTURE_REJECTED_LABEL",
    "emit_agent_result",
    "emit_agent_start",
    "emit_output_rejected",
    "emit_static_gate",
    "emit_syntax_gate",
    "sections_rejected_label",
]

INVALID_RESPONSE_CODE = "LLM_INVALID_RESPONSE"
TASK_STRUCTURE_REJECTED_LABEL = "rejected: invalid task structure"
_SECTION_LABEL = re.compile(r"rejected: missing [0-9]+/[0-9]+ sections(?:, retrying)?")


def _agent_event(
    request: AgentRequest,
    phase: MapPhase,
    status: MapStatus,
    ts: datetime,
) -> MapEvent | None:
    run_id = request.metadata.get("runId")
    if not isinstance(run_id, str) or not run_id:
        return None
    agent_id = request.agent_id or ""
    return MapEvent(
        id=f"{request.request_id}:agent:{phase}",
        ts=ts,
        run_id=run_id,
        span_id=request.request_id,
        type="agent",
        station="agents",
        phase=phase,
        status=status,
        label=clean_label(agent_id),
        task_id=request.task_id,
        project_id=request.project_id,
        agent_id=agent_id or None,
    )


def emit_agent_start(request: AgentRequest, ts: datetime) -> None:
    """Reports that an agent execution started, at the given time."""
    event = _agent_event(request, "start", "running", ts)
    if event is not None:
        emit_safely(default_map_tap(), event)


def emit_agent_result(request: AgentRequest, result: AgentResult, started_at: datetime) -> None:
    """Reports an execution's end from its result: status and first error."""
    duration = result.metrics.duration_seconds
    event = _agent_event(
        request, "end", _result_status(result), started_at + timedelta(seconds=duration)
    )
    if event is None:
        return
    error_code = result.errors[0].code if result.errors else None
    stamped = event.model_copy(
        update={"duration_ms": int(duration * 1000), "error_code": error_code}
    )
    emit_safely(default_map_tap(), stamped)


def sections_rejected_label(missing: int, total: int, retrying: bool) -> str:
    """Counts-only rejection label; section names never reach the map."""
    suffix = ", retrying" if retrying else ""
    return f"rejected: missing {missing}/{total} sections{suffix}"


def emit_output_rejected(request: AgentRequest, label: str) -> None:
    """Reports one rejected model output as a moment pulse.

    Callers invoke this exactly once per rejection, at the point the
    output is judged unusable. Without an ambient map context (the
    execution is not being observed) nothing is emitted.
    """
    context = current_map_context()
    if context is None:
        return
    ts = context.started_at + timedelta(milliseconds=context.elapsed_ms)
    event = _agent_event(request, "moment", "error", ts)
    if event is None:
        return
    stamped = event.model_copy(
        update={
            "label": _rejected_label(label),
            "error_code": INVALID_RESPONSE_CODE,
            "attempt": context.calls or None,
        }
    )
    emit_safely(default_map_tap(), stamped)


def _rejected_label(label: str) -> str:
    if label == TASK_STRUCTURE_REJECTED_LABEL or _SECTION_LABEL.fullmatch(label):
        return clean_label(label)
    return "rejected: invalid output"


def _int_stat(stats: dict[str, Any], key: str) -> int:
    val = stats.get(key, 0)
    return val if isinstance(val, int) else 0


def emit_syntax_gate(request: AgentRequest, stats: dict[str, Any]) -> None:
    """Reports a counts-only syntax-gate moment pulse on the gates station."""
    context = current_map_context()
    run_id = request.metadata.get("runId")
    if context is None or not isinstance(run_id, str) or not run_id:
        return
    ts = context.started_at + timedelta(milliseconds=context.elapsed_ms)
    failed = _int_stat(stats, "failed")
    label = clean_label(
        f"syntax gate ({stats.get('mode', 'enforce')}): "
        f"checked={_int_stat(stats, 'filesChecked')} detected={_int_stat(stats, 'detected')} "
        f"repaired={_int_stat(stats, 'repaired')} failed={failed}"
    )
    event = MapEvent(
        id=f"{request.request_id}:gate:syntax",
        ts=ts,
        run_id=run_id,
        span_id=request.request_id,
        type="gate",
        station="gates",
        phase="moment",
        status="error" if failed > 0 else "ok",
        label=label,
        task_id=request.task_id,
        project_id=request.project_id,
        agent_id=request.agent_id or None,
    )
    emit_safely(default_map_tap(), event)


def _count_from(src: Mapping[str, Any], *keys: str) -> int:
    for key in keys:
        val = src.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    return 0


def _static_gate_ts(src: Mapping[str, Any]) -> datetime:
    explicit = src.get("ts")
    if isinstance(explicit, datetime):
        return explicit
    context = current_map_context()
    if context is not None:
        return context.started_at + timedelta(milliseconds=context.elapsed_ms)
    return datetime(1970, 1, 1, tzinfo=UTC)


def _static_gate_event(src: Mapping[str, Any], run_id: str, task_id: str) -> MapEvent:
    mode = str(src.get("mode") or "enforce")
    checked = _count_from(src, "checked")
    passed = _count_from(src, "passed")
    blocked = _count_from(src, "blockedReview", "blocked_review")
    infra = _count_from(src, "infraFailures", "infra_failures")
    skipped = _count_from(src, "skipped")
    rid = run_id or "static-gate"
    label = clean_label(
        f"static gate ({mode}): checked={checked} passed={passed} "
        f"blocked={blocked} infra={infra} skipped={skipped}"
    )
    return MapEvent(
        id=f"{rid}:gate:static",
        ts=_static_gate_ts(src),
        run_id=rid,
        span_id=f"{rid}:static",
        type="gate",
        station="gates",
        phase="moment",
        status="error" if blocked > 0 or infra > 0 else "ok",
        label=label,
        task_id=task_id or None,
    )


def emit_static_gate(
    stats: Mapping[str, Any] | None = None,
    *,
    run_id: str = "",
    task_id: str = "",
    **counts: object,
) -> None:
    """Report a counts-only pre-review static-gate moment pulse on the gates station."""
    src: Mapping[str, Any] = stats if stats is not None else counts
    emit_safely(default_map_tap(), _static_gate_event(src, run_id, task_id))


def _result_status(result: AgentResult) -> MapStatus:
    if result.status == "SUCCESS":
        return "ok"
    if result.status in ("REJECTED", "CANCELLED"):
        return "blocked"
    return "error"
