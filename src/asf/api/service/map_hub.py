"""The live map hub: bounded per-run pulse history for the dashboard.

One hub lives in the API process. Drive threads (agent taps) and the
engine's publisher append pulses; the map's SSE handler polls the
history with a cursor, so no asyncio object is ever touched from a
worker thread. History is memory-only: a run's pulses are dropped
once the run has been closed for a while, or when the run cap needs
the room. ``emit`` is O(1) and never raises - the map must not be
able to break a run.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field

from asf.api.service.map_closure import close_unknown_spans
from asf.contracts.map_events import MapEvent

__all__ = [
    "MAX_REJECTED_RUNS",
    "MapHub",
    "active_map_hub",
    "live_map_enabled",
    "set_active_map_hub",
]

MAX_EVENTS_PER_RUN = 1000
MAX_RUNS = 16
MAX_REJECTED_RUNS = 64
CLOSED_RUN_TTL_SECONDS = 600.0
_CAPACITY_REASON = "capacity"
ENV_LIVE_MAP = "ASF_LIVE_MAP"
ENV_MAX_RUNS = "ASF_LIVE_MAP_MAX_RUNS"
ENV_CLOSED_TTL = "ASF_LIVE_MAP_CLOSED_TTL_SECONDS"


def _env_positive(raw: str | None, default: float) -> float:
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _is_error(event: MapEvent) -> bool:
    return (
        event.phase in ("end", "moment")
        and event.status in ("error", "blocked")
        and not event.outcome_unknown
    )


class _Counters:
    """Cumulative totals for one run: unlike the bounded history
    these never drop entries, so dashboard totals stay true after
    the history evicts old pulses."""

    def __init__(self) -> None:
        self.station_totals: dict[str, int] = {}
        self.agent_totals: dict[str, int] = {}
        self.station_errors: dict[str, int] = {}
        self.used_tokens: int = 0
        self.used_calls: int = 0

    def count(self, event: MapEvent) -> None:
        """Fold one pulse into the cumulative counters."""
        if event.metadata_update:
            return
        if event.phase in ("start", "moment"):
            self.station_totals[event.station] = self.station_totals.get(event.station, 0) + 1
            if event.agent_id:
                self.agent_totals[event.agent_id] = self.agent_totals.get(event.agent_id, 0) + 1
        if _is_error(event):
            self.station_errors[event.station] = self.station_errors.get(event.station, 0) + 1
        if event.type == "model" and event.phase == "end":
            self.used_calls += 1
            self.used_tokens += (event.prompt_tokens or 0) + (event.completion_tokens or 0)


class _RunHistory:
    def __init__(self, *, partial: bool = False) -> None:
        self.events: deque[MapEvent] = deque(maxlen=MAX_EVENTS_PER_RUN)
        self.event_ids: set[str] = set()
        self.seen: int = 0
        self.closed_at: float | None = None
        self.last_seen: float = 0.0
        self.counters = _Counters()
        self.partial: bool = partial


@dataclass
class _AdmissionState:
    rejected: dict[str, tuple[float, str | None]] = field(default_factory=dict)
    uncertain: bool = False
    max_rejected: int = MAX_REJECTED_RUNS


class MapHub:
    """Thread-safe bounded store of map pulses, grouped by run."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, _RunHistory] = {}
        self._admission = _AdmissionState()
        self._limit_tokens: int | None = None
        self._limit_calls: int | None = None
        self._max_runs = int(_env_positive(os.environ.get(ENV_MAX_RUNS), float(MAX_RUNS)))
        self._closed_ttl = _env_positive(os.environ.get(ENV_CLOSED_TTL), CLOSED_RUN_TTL_SECONDS)

    def set_budget_limits(self, limit_tokens: int | None, limit_calls: int | None) -> None:
        self._limit_tokens = limit_tokens
        self._limit_calls = limit_calls

    def delivery_limits(self) -> tuple[int, float]:
        return self._max_runs, self._closed_ttl

    def emit(self, event: MapEvent) -> None:
        # The map must never break a run: any hub failure is swallowed.
        with suppress(Exception), self._lock:
            now = time.monotonic()
            history = self._history_for(event.run_id, now)
            if history is None or event.id in history.event_ids:
                return
            if event.metadata_update and not self._has_span(history, event.span_id):
                return
            self._append_event(history, event, now)
            self._sweep_locked(now)

    @staticmethod
    def _has_span(history: _RunHistory, span_id: str) -> bool:
        return any(
            item.span_id == span_id and item.phase in ("start", "end") for item in history.events
        )

    @staticmethod
    def _append_event(history: _RunHistory, event: MapEvent, now: float) -> None:
        if len(history.events) == MAX_EVENTS_PER_RUN:
            history.event_ids.discard(history.events[0].id)
        history.events.append(event)
        history.event_ids.add(event.id)
        history.counters.count(event)
        history.seen += 1
        history.last_seen = now
        if event.type == "run" and event.status != "running":
            history.closed_at = now

    def mark_closed(self, run_id: str) -> None:
        with self._lock:
            history = self._runs.get(run_id)
            if history is not None and history.closed_at is None:
                history.closed_at = time.monotonic()

    def snapshot(self, run_id: str, since: int = 0) -> tuple[list[MapEvent], int]:
        """Events for a run from cursor ``since``, plus the next cursor."""
        with self._lock:
            history = self._runs.get(run_id)
            if history is None:
                return [], 0
            events = list(history.events)
            seen = history.seen
            closed = history.closed_at is not None
        dropped = seen - len(events)
        start = max(0, since - dropped)
        fresh = events[start:]
        if closed and since == 0:
            fresh = close_unknown_spans(fresh)
        return fresh, seen

    def has_run(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._runs

    def is_partial(self, run_id: str) -> bool:
        with self._lock:
            history = self._runs.get(run_id)
            return history.partial if history is not None else False

    def rejection_reason(self, run_id: str) -> str | None:
        with self._lock:
            self._expire_locked(time.monotonic())
            if run_id in self._runs:
                return None
            entry = self._admission.rejected.get(run_id)
            if entry is not None:
                return entry[1]
            if (
                self._admission.uncertain
                and len(self._admission.rejected) >= self._admission.max_rejected
            ):
                return _CAPACITY_REASON
            return None

    def budget(self, run_id: str) -> dict[str, int | bool | None]:
        """Token/call usage from the run's cumulative counters."""
        with self._lock:
            history = self._runs.get(run_id)
            used_tokens = history.counters.used_tokens if history is not None else 0
            used_calls = history.counters.used_calls if history is not None else 0
            partial = history.partial if history is not None else False
        return {
            "usedTokens": used_tokens,
            "limitTokens": self._limit_tokens,
            "usedCalls": used_calls,
            "limitCalls": self._limit_calls,
            "partial": partial,
        }

    def counters(self, run_id: str) -> dict[str, dict[str, int]]:
        """Cumulative per-station, per-agent and per-station-error totals."""
        with self._lock:
            history = self._runs.get(run_id)
            if history is None:
                return {"stations": {}, "agents": {}, "errors": {}}
            return {
                "stations": dict(history.counters.station_totals),
                "agents": dict(history.counters.agent_totals),
                "errors": dict(history.counters.station_errors),
            }

    def _history_for(self, run_id: str, now: float) -> _RunHistory | None:
        self._expire_locked(now)
        history = self._runs.get(run_id)
        if history is not None:
            return history
        if self._is_rejected_locked(run_id):
            return None
        if len(self._runs) >= self._max_runs and not self._evict_closed_locked(now):
            self._record_rejected_locked(run_id, now, _CAPACITY_REASON)
            return None
        history = _RunHistory(partial=self._admission.uncertain)
        self._runs[run_id] = history
        return history

    def _is_rejected_locked(self, run_id: str) -> bool:
        if run_id in self._admission.rejected:
            return True
        return (
            self._admission.uncertain
            and len(self._admission.rejected) >= self._admission.max_rejected
        )

    def _record_rejected_locked(self, run_id: str, now: float, reason: str | None) -> None:
        expires_at = now + self._closed_ttl
        existing = self._admission.rejected.get(run_id)
        if existing is not None:
            self._admission.rejected[run_id] = (expires_at, existing[1] or reason)
            return
        if len(self._admission.rejected) < self._admission.max_rejected:
            self._admission.rejected[run_id] = (expires_at, reason)
            return
        self._admission.uncertain = True

    def _evict_closed_locked(self, now: float) -> bool:
        closed = [r for r, h in self._runs.items() if h.closed_at is not None]
        if not closed:
            return False
        oldest = min(closed, key=lambda r: self._runs[r].last_seen)
        del self._runs[oldest]
        self._record_rejected_locked(oldest, now, None)
        return True

    def _expire_locked(self, now: float) -> None:
        stale = [
            run_id
            for run_id, history in self._runs.items()
            if history.closed_at is not None and now - history.closed_at > self._closed_ttl
        ]
        for run_id in stale:
            del self._runs[run_id]
            self._record_rejected_locked(run_id, now, None)
        expired_rejected = [
            run_id
            for run_id, (expires_at, _) in self._admission.rejected.items()
            if now >= expires_at
        ]
        for run_id in expired_rejected:
            del self._admission.rejected[run_id]
            self._admission.uncertain = True

    def _sweep_locked(self, now: float) -> None:
        self._expire_locked(now)
        while len(self._runs) > self._max_runs:
            if not self._evict_closed_locked(now):
                break


_active_hub: MapHub | None = None


def set_active_map_hub(hub: MapHub | None) -> None:
    global _active_hub
    _active_hub = hub


def active_map_hub() -> MapHub | None:
    return _active_hub


def live_map_enabled() -> bool:
    """The ASF_LIVE_MAP switch: on unless explicitly set to 0/false/no."""
    raw = os.environ.get(ENV_LIVE_MAP, "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}
