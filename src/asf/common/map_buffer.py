"""Bounded, priority-aware storage for pending map events."""

from __future__ import annotations

from collections import deque

from asf.common.constants.map_delivery import MAX_PENDING_MAP_EVENTS
from asf.contracts.map_events import MapEvent

MAX_PENDING_EVENTS_PER_RUN = MAX_PENDING_MAP_EVENTS


def is_protected_event(event: MapEvent) -> bool:
    return (
        event.phase == "end"
        or event.status == "error"
        or event.type in ("gate", "run")
        or event.station == "gates"
    )


def _progress_update(event: MapEvent) -> bool:
    if is_protected_event(event) or event.phase != "moment":
        return False
    counts = (event.tests_passed, event.tests_failed, event.tests_skipped, event.tests_total)
    return (
        event.metadata_update is True
        or event.progress is not None
        or any(count is not None for count in counts)
    )


def _eligible(event: MapEvent, incoming: MapEvent, per_run: bool) -> bool:
    return not per_run or event.run_id == incoming.run_id


class MapEventBuffer:
    def __init__(self) -> None:
        self._events: deque[MapEvent] = deque()
        self._counts: dict[str, int] = {}
        self.dropped_events = 0
        self.dropped_protected_events = 0

    def append(self, event: MapEvent) -> MapEvent | None:
        dropped = None
        if self._counts.get(event.run_id, 0) >= MAX_PENDING_EVENTS_PER_RUN:
            accepted, dropped = self._make_room(event, per_run=True)
            if not accepted:
                return dropped
        elif len(self._events) >= MAX_PENDING_MAP_EVENTS:
            accepted, dropped = self._make_room(event, per_run=False)
            if not accepted:
                return dropped
        self._events.append(event)
        self._counts[event.run_id] = self._counts.get(event.run_id, 0) + 1
        return dropped

    def _make_room(self, incoming: MapEvent, *, per_run: bool) -> tuple[bool, MapEvent]:
        index = self._eviction_index(incoming, per_run=per_run)
        if index is None:
            self._count_drop(incoming)
            return False, incoming
        dropped = self._events[index]
        del self._events[index]
        self._decrement(dropped.run_id)
        self._count_drop(dropped)
        return True, dropped

    def _eviction_index(self, incoming: MapEvent, *, per_run: bool) -> int | None:
        for index, event in enumerate(self._events):
            if _eligible(event, incoming, per_run) and _progress_update(event):
                return index
        for index, event in enumerate(self._events):
            if _eligible(event, incoming, per_run) and not is_protected_event(event):
                return index
        if is_protected_event(incoming):
            return next(
                index
                for index, event in enumerate(self._events)
                if _eligible(event, incoming, per_run)
            )
        return None

    def _count_drop(self, event: MapEvent) -> None:
        self.dropped_events += 1
        if is_protected_event(event):
            self.dropped_protected_events += 1

    def pop(self) -> MapEvent:
        event = self._events.popleft()
        self._decrement(event.run_id)
        return event

    def remove_events(self, event_ids: set[int]) -> list[MapEvent]:
        removed = [event for event in self._events if id(event) in event_ids]
        self._events = deque(event for event in self._events if id(event) not in event_ids)
        for event in removed:
            self._decrement(event.run_id)
        return removed

    def event_ids_for_run(self, run_id: str, *, unprotected_only: bool = False) -> set[int]:
        return {
            id(event)
            for event in self._events
            if event.run_id == run_id and (not unprotected_only or not is_protected_event(event))
        }

    def _decrement(self, run_id: str) -> None:
        remaining = self._counts[run_id] - 1
        if remaining:
            self._counts[run_id] = remaining
        else:
            del self._counts[run_id]

    def __len__(self) -> int:
        return len(self._events)
