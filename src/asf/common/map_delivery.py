"""Bounded asynchronous delivery of immutable map events."""

from __future__ import annotations

import logging
import threading
import time
import weakref
from dataclasses import dataclass, field
from typing import Protocol

from asf.common.constants.map_delivery import (
    MAP_DELIVERY_COOLDOWN_SECONDS,
    MAP_DELIVERY_MONITOR_SECONDS,
    MAP_DELIVERY_RETENTION_SECONDS,
    MAP_DELIVERY_TIMEOUT_SECONDS,
    MAP_DELIVERY_WARNING_SECONDS,
    MAX_TRACKED_MAP_RUNS,
)
from asf.common.map_buffer import MapEventBuffer, is_protected_event
from asf.contracts.map_events import MapEvent

logger = logging.getLogger(__name__)


class EventSink(Protocol):
    def emit(self, event: MapEvent) -> None: ...


@dataclass
class _Recovery:
    recovery_pending: bool = False
    recovery_attempted: bool = False
    disabled: bool = False


@dataclass
class _RunStats:
    dropped: int = 0
    protected: int = 0
    recovery: _Recovery = field(default_factory=_Recovery)
    closed_at: float | None = None
    uncertain: bool = False


RunKey = tuple[int, str]
SinkReference = tuple[int, weakref.ReferenceType[EventSink]]


@dataclass
class _RunRegistry:
    runs: dict[RunKey, _RunStats] = field(default_factory=dict)
    rejected: dict[RunKey, float] = field(default_factory=dict)
    evicted: dict[RunKey, float] = field(default_factory=dict)
    uncertain: bool = False
    lost_history: bool = False
    capacity: int = MAX_TRACKED_MAP_RUNS
    retention: float = MAP_DELIVERY_RETENTION_SECONDS
    sinks: dict[int, weakref.ReferenceType[EventSink]] = field(default_factory=dict)


@dataclass
class _Flight:
    run_id: str | None = None
    sink_id: int | None = None
    started: float = 0.0
    paused: bool = False
    resume_at: float = 0.0
    last_warning: float = 0.0


@dataclass
class _Delivery:
    lock: threading.Lock = field(default_factory=threading.Lock)
    wake: threading.Event = field(default_factory=threading.Event)
    stop: threading.Event = field(default_factory=threading.Event)
    events: MapEventBuffer = field(default_factory=MapEventBuffer)
    registry: _RunRegistry = field(default_factory=_RunRegistry)
    sinks: dict[int, SinkReference] = field(default_factory=dict)
    flight: _Flight = field(default_factory=_Flight)
    started: bool = False
    threads: tuple[threading.Thread, threading.Thread] | None = None


_delivery = _Delivery()


def configure_map_delivery(capacity: int, retention: float) -> None:
    with _delivery.lock:
        _delivery.registry.capacity = capacity
        _delivery.registry.retention = retention


def _discard_run(
    key: RunKey, *, preserve_protected: bool = False, delivery: _Delivery | None = None
) -> None:
    target = delivery or _delivery
    run_events = target.events.event_ids_for_run(key[1], unprotected_only=preserve_protected)
    event_ids = {
        event_id
        for event_id, (sink_id, _) in target.sinks.items()
        if sink_id == key[0] and event_id in run_events
    }
    for event in target.events.remove_events(event_ids):
        target.sinks.pop(id(event), None)
        _record_drop(event, key, target)


def _forget_run(key: RunKey, *, remember: bool = False) -> None:
    _discard_run(key)
    _delivery.registry.runs.pop(key, None)
    _delivery.registry.lost_history = True
    if remember:
        registry = _delivery.registry
        if len(registry.evicted) < registry.capacity:
            registry.evicted[key] = time.monotonic() + registry.retention
        else:
            registry.uncertain = True


def _expire_dead_sinks() -> None:
    registry = _delivery.registry
    dead_sinks = {sink_id for sink_id, ref in registry.sinks.items() if ref() is None}
    for key in list(registry.runs):
        if key[0] in dead_sinks:
            _forget_run(key)
    for key in list(registry.rejected):
        if key[0] in dead_sinks:
            del registry.rejected[key]
    for key in list(registry.evicted):
        if key[0] in dead_sinks:
            del registry.evicted[key]
    for sink_id in dead_sinks:
        del registry.sinks[sink_id]


def _is_inflight(key: RunKey) -> bool:
    return key == (_delivery.flight.sink_id, _delivery.flight.run_id)


def _expire_closed_runs(now: float) -> None:
    registry = _delivery.registry
    expired = [
        key
        for key, stats in registry.runs.items()
        if stats.closed_at is not None
        and now - stats.closed_at >= registry.retention
        and not _is_inflight(key)
    ]
    for key in expired:
        _forget_run(key, remember=True)


def _expire_rejections(now: float) -> None:
    registry = _delivery.registry
    rejected = [key for key, until in registry.rejected.items() if now >= until]
    for key in rejected:
        del registry.rejected[key]
        registry.uncertain = True
    evicted = [key for key, until in registry.evicted.items() if now >= until]
    for key in evicted:
        del registry.evicted[key]
        registry.uncertain = True


def _prune_sink_refs() -> None:
    registry = _delivery.registry
    active_sinks = {key[0] for key in (*registry.runs, *registry.rejected, *registry.evicted)}
    for sink_id in list(registry.sinks):
        if sink_id not in active_sinks:
            del registry.sinks[sink_id]


def _expire_runs() -> None:
    _expire_dead_sinks()
    now = time.monotonic()
    _expire_closed_runs(now)
    _expire_rejections(now)
    _prune_sink_refs()


def _evict_closed_run() -> bool:
    candidates = [
        (stats.closed_at, key)
        for key, stats in _delivery.registry.runs.items()
        if stats.closed_at is not None and not _is_inflight(key)
    ]
    if not candidates:
        return False
    _, key = min(candidates)
    _forget_run(key, remember=True)
    return True


def _reject_run(key: RunKey) -> None:
    registry = _delivery.registry
    if len(registry.rejected) < registry.capacity:
        registry.rejected[key] = time.monotonic() + registry.retention
    else:
        registry.uncertain = True


def _admit(key: RunKey) -> _RunStats | None:
    _expire_runs()
    registry = _delivery.registry
    stats = registry.runs.get(key)
    if stats is not None:
        return stats
    if key in registry.rejected or key in registry.evicted:
        return None
    if registry.uncertain and len(registry.rejected) >= registry.capacity:
        return None
    if len(registry.runs) >= registry.capacity and not _evict_closed_run():
        _reject_run(key)
        return None
    stats = _RunStats(uncertain=registry.uncertain)
    registry.runs[key] = stats
    return stats


def start_map_delivery() -> None:
    delivery = _delivery
    with delivery.lock:
        if delivery.started:
            return
        delivery.stop.clear()
        delivery.started = True
        worker = threading.Thread(
            target=_worker, args=(delivery,), daemon=True, name="map-delivery"
        )
        monitor = threading.Thread(
            target=_monitor, args=(delivery,), daemon=True, name="map-delivery-monitor"
        )
        delivery.threads = (worker, monitor)
        worker.start()
        monitor.start()


def stop_map_delivery(timeout: float = 2.0) -> None:
    delivery = _delivery
    with delivery.lock:
        if not delivery.started:
            return
        threads = delivery.threads
        delivery.stop.set()
        delivery.wake.set()
    if threads is not None:
        for thread in threads:
            thread.join(timeout=timeout)
    with delivery.lock:
        if threads is None or not any(thread.is_alive() for thread in threads):
            delivery.threads = None
            delivery.started = False


def _enqueue(event: MapEvent, key: RunKey, reference: weakref.ReferenceType[EventSink]) -> None:
    _delivery.sinks[id(event)] = (key[0], reference)
    dropped = _delivery.events.append(event)
    if dropped is not None:
        dropped_sink, _ = _delivery.sinks.pop(id(dropped))
        _record_drop(dropped, (dropped_sink, dropped.run_id))
    _delivery.wake.set()


def _accept_event(event: MapEvent, key: RunKey, stats: _RunStats) -> bool:
    if stats.closed_at is not None and event.phase != "end" and not event.metadata_update:
        _record_drop(event, key)
        return False
    if event.type == "run" and event.status != "running":
        stats.closed_at = time.monotonic()
    if _delivery.flight.paused or stats.recovery.disabled:
        _record_drop(event, key)
        return False
    return True


def _warn_untracked_sink() -> None:
    now = time.monotonic()
    if now - _delivery.flight.last_warning >= MAP_DELIVERY_WARNING_SECONDS:
        _delivery.flight.last_warning = now
        logger.warning("Map event sink cannot be weakly referenced; counters are incomplete")


def submit_map_event(sink: EventSink, event: MapEvent) -> None:
    start_map_delivery()
    event = event.model_copy()
    with _delivery.lock:
        try:
            reference = weakref.ref(sink)
        except TypeError:
            _delivery.registry.uncertain = True
            _warn_untracked_sink()
            return
        _expire_runs()
        sink_id = id(sink)
        key = (sink_id, event.run_id)
        stats = _admit(key)
        if stats is None:
            if key in _delivery.registry.rejected:
                _delivery.registry.sinks[sink_id] = reference
            return
        _delivery.registry.sinks[sink_id] = reference
        if _accept_event(event, key, stats):
            _enqueue(event, key, reference)


def map_delivery_stats(run_id: str, sink: EventSink) -> tuple[int | None, int | None, bool]:
    with _delivery.lock:
        _expire_runs()
        key = (id(sink), run_id)
        stats = _delivery.registry.runs.get(key)
        if stats is None:
            if key in _delivery.registry.rejected:
                return None, None, True
            if _delivery.registry.uncertain and len(_delivery.registry.rejected) >= (
                _delivery.registry.capacity
            ):
                return None, None, True
            if _delivery.registry.uncertain or _delivery.registry.lost_history:
                return None, None, False
            return 0, 0, False
        if stats.uncertain:
            return None, None, _delivery.flight.paused or stats.recovery.disabled
        return stats.dropped, stats.protected, _delivery.flight.paused or stats.recovery.disabled


def _record_drop(event: MapEvent, key: RunKey, delivery: _Delivery | None = None) -> None:
    target = delivery or _delivery
    stats = target.registry.runs.get(key)
    if stats is None:
        return
    stats.dropped += 1
    if is_protected_event(event):
        stats.protected += 1


def _take_event(delivery: _Delivery | None = None) -> MapEvent | None:
    target = delivery or _delivery
    with target.lock:
        flight = target.flight
        if flight.paused or time.monotonic() < flight.resume_at or not target.events:
            target.wake.clear()
            return None
        event = target.events.pop()
        sink_id, _ = target.sinks[id(event)]
        stats = target.registry.runs[(sink_id, event.run_id)]
        if stats.recovery.recovery_pending:
            stats.recovery.recovery_pending = False
            stats.recovery.recovery_attempted = True
        flight.run_id = event.run_id
        flight.sink_id = sink_id
        flight.started = time.monotonic()
        return event


def _deliver_event(event: MapEvent, delivery: _Delivery | None = None) -> None:
    target = delivery or _delivery
    with target.lock:
        reference = target.sinks.pop(id(event), None)
        sink = reference[1]() if reference is not None else None
        sink_id = reference[0] if reference is not None else target.flight.sink_id
    if sink is None:
        with target.lock:
            if sink_id is not None:
                _record_drop(event, (sink_id, event.run_id), target)
        return
    try:
        sink.emit(event)
    except Exception:
        with target.lock:
            if sink_id is not None:
                _record_drop(event, (sink_id, event.run_id), target)
        logger.debug("Map event delivery failed", exc_info=False)


def _complete_event(event: MapEvent, delivery: _Delivery | None = None) -> None:
    target = delivery or _delivery
    with target.lock:
        flight = target.flight
        if event.type == "run" and event.status != "running" and flight.sink_id is not None:
            _discard_run((flight.sink_id, event.run_id), preserve_protected=True, delivery=target)
        if flight.paused:
            flight.resume_at = time.monotonic() + MAP_DELIVERY_COOLDOWN_SECONDS
        flight.run_id = None
        flight.sink_id = None
        flight.started = 0.0
        flight.paused = False
        target.wake.set()


def _worker(delivery: _Delivery | None = None) -> None:
    target = delivery or _delivery
    while not target.stop.is_set():
        event = _take_event(target)
        if event is None:
            target.wake.wait(timeout=MAP_DELIVERY_MONITOR_SECONDS)
            continue
        try:
            _deliver_event(event, target)
        finally:
            _complete_event(event, target)
            del event


def _monitor(delivery: _Delivery | None = None) -> None:
    target = delivery or _delivery
    while not target.stop.wait(timeout=MAP_DELIVERY_MONITOR_SECONDS):
        _check_timeout(target)


def _check_timeout(delivery: _Delivery | None = None) -> None:
    target = delivery or _delivery
    with target.lock:
        flight = target.flight
        now = time.monotonic()
        if flight.paused or flight.run_id is None or flight.sink_id is None:
            return
        if now - flight.started < MAP_DELIVERY_TIMEOUT_SECONDS:
            return
        flight.paused = True
        stats = target.registry.runs.get((flight.sink_id, flight.run_id))
        if stats is not None:
            if stats.recovery.recovery_attempted:
                stats.recovery.disabled = True
            else:
                stats.recovery.recovery_pending = True
        _drop_pending(target)
        if now - flight.last_warning < MAP_DELIVERY_WARNING_SECONDS:
            return
        flight.last_warning = now
        dropped = sum(s.dropped for s in target.registry.runs.values())
    logger.warning("Map delivery paused: %d worker stuck, %d events dropped", 1, dropped)


def _drop_pending(delivery: _Delivery | None = None) -> None:
    target = delivery or _delivery
    while target.events:
        event = target.events.pop()
        sink_id, _ = target.sinks.pop(id(event))
        _record_drop(event, (sink_id, event.run_id), target)
