from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

from asf.common.map_buffer import MapEventBuffer
from asf.contracts.map_events import MapEvent


def event(index: int, **overrides: object) -> MapEvent:
    values = {
        "id": str(index),
        "ts": datetime(2026, 1, 1, tzinfo=UTC),
        "run_id": "run",
        "span_id": str(index),
        "type": "tool",
        "station": "shell",
        "phase": "start",
        "status": "running",
        "label": "command",
    }
    values.update(overrides)
    return MapEvent.model_validate(values)


def test_buffer_evicts_progress_before_ordinary_events_and_preserves_order() -> None:
    buffer = MapEventBuffer()
    with patch("asf.common.map_buffer.MAX_PENDING_EVENTS_PER_RUN", 3):
        buffer.append(event(1))
        buffer.append(event(2, phase="moment", progress=20))
        buffer.append(event(3, phase="end", status="ok"))
        buffer.append(event(4))
    assert [buffer.pop().id for _ in range(len(buffer))] == ["1", "3", "4"]
    assert buffer.dropped_events == 1
    assert buffer.dropped_protected_events == 0


def test_buffer_drops_oldest_protected_only_for_new_protected_event() -> None:
    buffer = MapEventBuffer()
    with patch("asf.common.map_buffer.MAX_PENDING_EVENTS_PER_RUN", 2):
        buffer.append(event(1, phase="end", status="ok"))
        buffer.append(event(2, status="error"))
        buffer.append(event(3))
        buffer.append(event(4, type="run"))
    assert [buffer.pop().id for _ in range(len(buffer))] == ["2", "4"]
    assert buffer.dropped_events == 2
    assert buffer.dropped_protected_events == 1


def test_buffer_evicts_oldest_ordinary_after_progress_updates() -> None:
    buffer = MapEventBuffer()
    with patch("asf.common.map_buffer.MAX_PENDING_EVENTS_PER_RUN", 2):
        buffer.append(event(1))
        buffer.append(event(2, type="gate"))
        buffer.append(event(3, phase="end", status="error"))
    assert [buffer.pop().id for _ in range(len(buffer))] == ["2", "3"]
    assert buffer.dropped_events == 1
    assert buffer.dropped_protected_events == 0


def test_buffer_capacity_is_isolated_per_run_and_order_is_preserved() -> None:
    buffer = MapEventBuffer()
    with patch("asf.common.map_buffer.MAX_PENDING_EVENTS_PER_RUN", 2):
        buffer.append(event(1, run_id="a", phase="end", status="ok"))
        buffer.append(event(2, run_id="b", phase="moment", progress=10))
        buffer.append(event(3, run_id="a", phase="end", status="ok"))
        dropped = buffer.append(event(4, run_id="a", phase="end", status="error"))
    assert dropped is not None and dropped.id == "1"
    assert [buffer.pop().id for _ in range(len(buffer))] == ["2", "3", "4"]
    assert buffer.dropped_protected_events == 1


def test_global_capacity_evicts_progress_before_protected_events() -> None:
    buffer = MapEventBuffer()
    with patch("asf.common.map_buffer.MAX_PENDING_MAP_EVENTS", 2):
        buffer.append(event(1, run_id="a", phase="end", status="ok"))
        buffer.append(event(2, run_id="b", phase="moment", progress=10))
        dropped = buffer.append(event(3, run_id="c", phase="end", status="error"))
    assert dropped is not None and dropped.id == "2"
    assert [buffer.pop().id for _ in range(len(buffer))] == ["1", "3"]
