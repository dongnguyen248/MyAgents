"""Reconcile open map spans without emitting synthetic telemetry."""

from __future__ import annotations

from datetime import datetime

from asf.contracts.map_events import MapEvent


def close_unknown_spans(events: list[MapEvent]) -> list[MapEvent]:
    open_spans: dict[str, MapEvent] = {}
    for event in events:
        if event.phase == "start":
            open_spans.setdefault(event.span_id, event)
        elif event.phase == "end":
            open_spans.pop(event.span_id, None)
    if not open_spans:
        return events
    ended_at = max(event.ts for event in events)
    return [*events, *(_unknown_end(event, ended_at) for event in open_spans.values())]


def _unknown_end(event: MapEvent, ended_at: datetime) -> MapEvent:
    return event.model_copy(
        update={
            "id": f"{event.span_id}:end:unknown",
            "phase": "end",
            "status": "blocked",
            "ts": ended_at,
            "outcome_unknown": True,
            "duration_ms": None,
        }
    )
