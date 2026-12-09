"""Shared span attribution and pulse emission helpers for map wrappers."""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from time import perf_counter

from asf.contracts.map_events import MapAction, MapEvent, MapPhase, MapStation, MapStatus
from asf.models.map_tap import current_map_context, default_map_tap, emit_safely
from asf.tools.local_process import dispatch_observer_notification
from asf.tools.ports import FileObservation

BoundValue = Callable[[], str | None]
_logger = logging.getLogger("asf.tools.map_wrap")
_TOOL_CALL_LOCK = threading.Lock()
_BOUND_TOOL_CALLS = itertools.count(1)


@dataclass(frozen=True)
class _Outcome:
    error_code: str | None = None
    duration_ms: int | None = None


@dataclass(frozen=True)
class _PulseSpec:
    station: MapStation
    label: str
    action: MapAction | None = None
    command_index: int | None = None
    command_total: int | None = None
    at: datetime | None = None


@dataclass
class _Span:
    span_id: str
    run_id: str
    spec: _PulseSpec
    task_id: str | None
    project_id: str | None
    agent_id: str | None
    parent_id: str | None
    started_at: datetime
    started_perf: float


class _Reporter:
    """Emits pulse pairs attributed to the current execution."""

    def __init__(self, bound_run: BoundValue | None, bound_project: BoundValue | None) -> None:
        self._bound_run = bound_run
        self._bound_project = bound_project

    def start(self, spec: _PulseSpec) -> _Span | None:
        try:
            return self._start(spec)
        except Exception:
            _logger.debug("Map span start failed", exc_info=False)
            return None

    def _start(self, spec: _PulseSpec) -> _Span | None:
        tap = default_map_tap()
        if tap is None:
            return None
        span = self._attributed_span(spec)
        if span is None:
            return None
        emit_safely(tap, self._event(span, "start", "running", _Outcome()))
        return span

    def end(
        self,
        span: _Span | None,
        status: MapStatus,
        error_code: str | None = None,
        duration_ms: int | None = None,
    ) -> datetime | None:
        try:
            return self._end(span, status, _Outcome(error_code, duration_ms))
        except Exception:
            _logger.debug("Map span end failed", exc_info=False)
            return None

    def _end(self, span: _Span | None, status: MapStatus, outcome: _Outcome) -> datetime | None:
        if span is None:
            return None
        tap = default_map_tap()
        if tap is None:
            return None
        duration_ms = outcome.duration_ms
        if duration_ms is None:
            duration_ms = int((perf_counter() - span.started_perf) * 1000)
        end = _Outcome(outcome.error_code, duration_ms)
        emit_safely(tap, self._event(span, "end", status, end))
        return span.started_at + timedelta(milliseconds=duration_ms)

    def _attributed_span(self, spec: _PulseSpec) -> _Span | None:
        ctx = current_map_context()
        if ctx is not None:
            with _TOOL_CALL_LOCK:
                ctx.tool_calls += 1
                tool_call = ctx.tool_calls
            return _Span(
                span_id=f"{ctx.request_id}:tool:{tool_call}",
                run_id=ctx.run_id,
                spec=spec,
                task_id=ctx.task_id,
                project_id=None,
                agent_id=ctx.agent_id,
                parent_id=ctx.request_id,
                started_at=spec.at or datetime.now(UTC),
                started_perf=perf_counter(),
            )
        return self._bound_span(spec)

    def _bound_span(self, spec: _PulseSpec) -> _Span | None:
        run_id = self._bound_run() if self._bound_run is not None else None
        if not run_id:
            return None
        with _TOOL_CALL_LOCK:
            tool_call = next(_BOUND_TOOL_CALLS)
        return _Span(
            span_id=f"run:{run_id}:tool:{tool_call}",
            run_id=run_id,
            spec=spec,
            task_id=None,
            project_id=self._bound_project() if self._bound_project is not None else None,
            agent_id=None,
            parent_id=None,
            started_at=spec.at or datetime.now(UTC),
            started_perf=perf_counter(),
        )

    def _event(
        self, span: _Span, phase: MapPhase, status: MapStatus, outcome: _Outcome
    ) -> MapEvent:
        return _span_event(span, phase, status, outcome)

    def file_counts(self, span: _Span | None, observation: FileObservation) -> None:
        _emit_file_counts(span, observation)


def _span_event(span: _Span, phase: MapPhase, status: MapStatus, outcome: _Outcome) -> MapEvent:
    ts = span.started_at
    if phase == "end" and outcome.duration_ms is not None:
        ts = ts + timedelta(milliseconds=outcome.duration_ms)
    return MapEvent(
        id=f"{span.span_id}:{phase}",
        ts=ts,
        run_id=span.run_id,
        span_id=span.span_id,
        type="tool",
        station=span.spec.station,
        phase=phase,
        status=status,
        label=span.spec.label,
        task_id=span.task_id,
        project_id=span.project_id,
        agent_id=span.agent_id,
        parent_id=span.parent_id,
        duration_ms=outcome.duration_ms,
        error_code=outcome.error_code,
        action=span.spec.action,
        command_index=span.spec.command_index,
        command_total=span.spec.command_total,
    )


def _emit_file_counts(span: _Span | None, observation: FileObservation) -> None:
    try:
        if span is None or observation.lines_added is None or observation.lines_removed is None:
            return
        tap = default_map_tap()
        if tap is None:
            return
        event = _span_event(span, "moment", "running", _Outcome()).model_copy(
            update={
                "id": f"{span.span_id}:counts",
                "ts": datetime.now(UTC),
                "metadata_update": True,
                "lines_added": observation.lines_added,
                "lines_removed": observation.lines_removed,
            }
        )
        emit_safely(tap, event)
    except Exception:
        _logger.debug("Map file count update failed", exc_info=False)


def _emit_detached_file_counts(
    span: _Span | None,
    callback: Callable[[FileObservation], None] | None,
    observation: FileObservation,
) -> None:
    if callback is not None:
        dispatch_observer_notification(partial(callback, observation))
    _emit_file_counts(span, observation)
