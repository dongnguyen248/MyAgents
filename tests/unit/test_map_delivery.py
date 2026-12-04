from __future__ import annotations

import multiprocessing
from unittest.mock import patch

from asf.common import map_delivery
from asf.contracts.map_events import MapEvent
from tests.unit.test_map_buffer import event


class Sink:
    def emit(self, event: MapEvent) -> None:
        pass


class NonWeakSink:
    __slots__ = ()

    def emit(self, event: MapEvent) -> None:
        pass


def _check_recovery_limit() -> None:
    delivery = map_delivery._Delivery()
    sink = Sink()
    with (
        patch.object(map_delivery, "_delivery", delivery),
        patch.object(map_delivery, "start_map_delivery"),
        patch.object(map_delivery.time, "monotonic") as clock,
    ):
        clock.return_value = 10.0
        map_delivery.submit_map_event(sink, event(1))
        first = map_delivery._take_event()
        assert first is not None
        clock.return_value = 20.0
        map_delivery._check_timeout()
        map_delivery._complete_event(first)
        clock.return_value = 22.0
        map_delivery.submit_map_event(sink, event(2))
        second = map_delivery._take_event()
        assert second is not None
        clock.return_value = 32.0
        map_delivery._check_timeout()
        map_delivery._complete_event(second)
        clock.return_value = 34.0
        map_delivery.submit_map_event(sink, event(3))
        assert map_delivery._take_event() is None
        assert map_delivery.map_delivery_stats("run", sink) == (1, 0, True)


def test_stalled_worker_allows_only_one_recovery_attempt_per_run() -> None:
    process = multiprocessing.get_context("spawn").Process(target=_check_recovery_limit)
    process.start()
    process.join(timeout=10)
    if process.is_alive():
        process.terminate()
        process.join()
        raise AssertionError("isolated delivery check timed out")
    assert process.exitcode == 0


def _check_run_capacity() -> None:
    delivery = map_delivery._Delivery()
    delivery.registry.capacity = 2
    delivery.registry.retention = 10.0
    sink = Sink()
    with (
        patch.object(map_delivery, "_delivery", delivery),
        patch.object(map_delivery, "start_map_delivery"),
        patch.object(map_delivery.time, "monotonic") as clock,
    ):
        clock.return_value = 10.0
        map_delivery.submit_map_event(sink, event(1, run_id="a"))
        map_delivery.submit_map_event(sink, event(2, run_id="b"))
        map_delivery.submit_map_event(sink, event(3, run_id="c"))
        assert map_delivery.map_delivery_stats("c", sink) == (None, None, True)
        map_delivery.submit_map_event(sink, event(4, run_id="a", type="run", status="ok"))
        map_delivery.submit_map_event(sink, event(5, run_id="d"))
        assert len(delivery.registry.runs) == 2
        assert map_delivery.map_delivery_stats("b", sink) == (0, 0, False)
        assert map_delivery.map_delivery_stats("a", sink) == (None, None, False)
        clock.return_value = 21.0
        map_delivery.submit_map_event(sink, event(6, run_id="b", type="run", status="ok"))
        map_delivery.submit_map_event(sink, event(7, run_id="c"))
        assert map_delivery.map_delivery_stats("c", sink) == (None, None, False)
        assert len(delivery.registry.runs) <= 2


def test_run_capacity_retention_and_uncertain_expiry() -> None:
    process = multiprocessing.get_context("spawn").Process(target=_check_run_capacity)
    process.start()
    process.join(timeout=10)
    if process.is_alive():
        process.terminate()
        process.join()
        raise AssertionError("isolated delivery capacity check timed out")
    assert process.exitcode == 0


def _check_untracked_drops() -> None:
    delivery = map_delivery._Delivery()
    delivery.registry.capacity = 1
    sink = Sink()
    with (
        patch.object(map_delivery, "_delivery", delivery),
        patch.object(map_delivery, "start_map_delivery"),
    ):
        map_delivery.submit_map_event(sink, event(1, run_id="a"))
        map_delivery.submit_map_event(sink, event(2, run_id="b"))
        map_delivery.submit_map_event(sink, event(3, run_id="c"))
        assert map_delivery.map_delivery_stats("c", sink) == (None, None, True)
        assert len(delivery.registry.rejected) == 1
        assert map_delivery.map_delivery_stats("a", sink) == (0, 0, False)
        other = NonWeakSink()
        map_delivery.submit_map_event(other, event(4, run_id="d"))
        assert map_delivery.map_delivery_stats("d", other) == (None, None, True)


def test_untracked_drops_are_never_reported_as_zero() -> None:
    process = multiprocessing.get_context("spawn").Process(target=_check_untracked_drops)
    process.start()
    process.join(timeout=10)
    if process.is_alive():
        process.terminate()
        process.join()
        raise AssertionError("isolated untracked drop check timed out")
    assert process.exitcode == 0
