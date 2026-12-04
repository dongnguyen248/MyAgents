from __future__ import annotations

import time
import unittest
from datetime import UTC, datetime

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.service.map_hub import MAX_EVENTS_PER_RUN, MAX_RUNS, MapHub
from asf.common import map_delivery
from asf.contracts.map_events import MapEvent

TS = datetime(2026, 11, 23, 9, 0, 0, tzinfo=UTC)


def make_event(run_id: str, number: int, **overrides: object) -> MapEvent:
    fields: dict[str, object] = {
        "id": f"evt-{run_id}-{number}",
        "ts": TS,
        "run_id": run_id,
        "span_id": f"span-{number}",
        "type": "model",
        "station": "model",
        "phase": "end",
        "status": "ok",
        "label": "fake-model",
        "prompt_tokens": 10,
        "completion_tokens": 5,
    }
    fields.update(overrides)
    return MapEvent.model_validate(fields)


class MapHubTests(unittest.TestCase):
    def test_closed_run_reconciles_open_span_without_counting_error(self) -> None:
        hub = MapHub()
        start = make_event("run-unknown", 1, phase="start", status="running")
        hub.emit(start)
        hub.mark_closed("run-unknown")
        first, _ = hub.snapshot("run-unknown")
        second, _ = hub.snapshot("run-unknown")
        self.assertEqual(first, second)
        self.assertEqual(first[-1].id, f"{start.span_id}:end:unknown")
        self.assertTrue(first[-1].outcome_unknown)
        self.assertEqual(first[-1].status, "blocked")
        self.assertEqual(hub.counters("run-unknown")["errors"], {})
        hub.emit(make_event("run-unknown", 2, span_id=start.span_id, status="ok"))
        after, _ = hub.snapshot("run-unknown")
        self.assertEqual([event.id for event in after], [start.id, "evt-run-unknown-2"])

    def test_unknown_end_is_not_an_error_but_real_blocked_end_is(self) -> None:
        hub = MapHub()
        hub.emit(make_event("run-errors", 1, status="blocked", outcome_unknown=True))
        hub.emit(make_event("run-errors", 2, status="blocked"))
        self.assertEqual(hub.counters("run-errors")["errors"], {"model": 1})

    def test_metadata_updates_ignore_orphans_and_duplicates_without_counting(self) -> None:
        hub = MapHub()
        start = make_event("run-1", 1, phase="start", status="running")
        end = make_event("run-1", 2, span_id=start.span_id, status="error")
        update = make_event(
            "run-1",
            3,
            span_id=start.span_id,
            phase="moment",
            metadata_update=True,
            lines_added=2,
            lines_removed=1,
        )
        orphan = make_event("run-1", 4, phase="moment", metadata_update=True, lines_added=4)
        for event in (start, end, update, update, orphan):
            hub.emit(event)
        events, _ = hub.snapshot("run-1")
        self.assertEqual([event.id for event in events], [start.id, end.id, update.id])
        self.assertEqual(hub.counters("run-1")["stations"], {"model": 1})
        self.assertEqual(hub.counters("run-1")["errors"], {"model": 1})

    def test_independent_error_moment_remains_visible_and_counted(self) -> None:
        hub = MapHub()
        event = make_event(
            "run-1", 1, type="agent", station="agents", phase="moment", status="error"
        )
        hub.emit(event)
        hub.emit(event)
        events, _ = hub.snapshot("run-1")
        self.assertEqual(events, [event])
        self.assertEqual(hub.counters("run-1")["stations"], {"agents": 1})
        self.assertEqual(hub.counters("run-1")["errors"], {"agents": 1})

    def test_snapshot_returns_events_in_order_with_cursor(self) -> None:
        hub = MapHub()
        hub.emit(make_event("run-1", 1))
        hub.emit(make_event("run-1", 2))
        events, cursor = hub.snapshot("run-1")
        self.assertEqual([e.id for e in events], ["evt-run-1-1", "evt-run-1-2"])
        self.assertEqual(cursor, 2)
        fresh, cursor = hub.snapshot("run-1", since=cursor)
        self.assertEqual(fresh, [])
        hub.emit(make_event("run-1", 3))
        fresh, cursor = hub.snapshot("run-1", since=cursor)
        self.assertEqual([e.id for e in fresh], ["evt-run-1-3"])
        self.assertEqual(cursor, 3)

    def test_unknown_run_snapshots_empty(self) -> None:
        hub = MapHub()
        self.assertEqual(hub.snapshot("nope"), ([], 0))
        self.assertFalse(hub.has_run("nope"))

    def test_history_is_bounded_per_run(self) -> None:
        hub = MapHub()
        for number in range(MAX_EVENTS_PER_RUN + 50):
            hub.emit(make_event("run-1", number))
        events, cursor = hub.snapshot("run-1")
        self.assertEqual(len(events), MAX_EVENTS_PER_RUN)
        self.assertEqual(cursor, MAX_EVENTS_PER_RUN + 50)
        self.assertEqual(events[0].id, "evt-run-1-50")

    def test_runs_are_capped_oldest_first(self) -> None:
        hub = MapHub()
        for number in range(MAX_RUNS):
            hub.emit(make_event(f"run-{number}", 1))
            hub.mark_closed(f"run-{number}")
        hub.emit(make_event(f"run-{MAX_RUNS}", 1))
        hub.emit(make_event(f"run-{MAX_RUNS + 1}", 1))
        self.assertFalse(hub.has_run("run-0"))
        self.assertFalse(hub.has_run("run-1"))
        self.assertTrue(hub.has_run(f"run-{MAX_RUNS + 1}"))

    def test_closed_run_is_swept_after_the_ttl(self) -> None:
        hub = MapHub()
        hub.emit(make_event("run-old", 1))
        hub.mark_closed("run-old")
        history = hub._runs["run-old"]
        history.closed_at = time.monotonic() - 10_000
        hub.emit(make_event("run-new", 1))
        self.assertFalse(hub.has_run("run-old"))
        self.assertTrue(hub.has_run("run-new"))

    def test_budget_sums_model_pulses_and_reports_limits(self) -> None:
        hub = MapHub()
        hub.set_budget_limits(1000, 10)
        hub.emit(make_event("run-1", 1))
        hub.emit(make_event("run-1", 2))
        hub.emit(make_event("run-1", 3, type="agent", station="agents"))
        budget = hub.budget("run-1")
        self.assertEqual(budget["usedTokens"], 30)
        self.assertEqual(budget["usedCalls"], 2)
        self.assertEqual(budget["limitTokens"], 1000)
        self.assertEqual(budget["limitCalls"], 10)

    def test_emit_never_raises_on_a_full_hub(self) -> None:
        hub = MapHub()
        for number in range(MAX_RUNS * 2):
            hub.emit(make_event(f"run-{number}", 1))
        hub.emit(make_event("run-final", 1))
        self.assertTrue(hub.has_run("run-0"))
        self.assertFalse(hub.has_run("run-final"))
        self.assertEqual(hub.rejection_reason("run-final"), "capacity")

    def test_counters_survive_history_eviction(self) -> None:
        hub = MapHub()
        total = MAX_EVENTS_PER_RUN + 50
        for number in range(total):
            hub.emit(make_event("run-1", number, phase="start", status="running"))
            hub.emit(make_event("run-1", number, id=f"evt-run-1-{number}-end"))
        events, _ = hub.snapshot("run-1")
        self.assertEqual(len(events), MAX_EVENTS_PER_RUN)
        counters = hub.counters("run-1")
        self.assertEqual(counters["stations"], {"model": total})
        budget = hub.budget("run-1")
        self.assertEqual(budget["usedCalls"], total)
        self.assertEqual(budget["usedTokens"], total * 15)

    def test_counters_track_agents_and_errors(self) -> None:
        hub = MapHub()
        hub.emit(make_event("run-1", 1, phase="start", status="running", agent_id="agent-test"))
        hub.emit(make_event("run-1", 2, status="error", agent_id="agent-test"))
        hub.emit(make_event("run-1", 3, type="agent", station="agents", phase="moment"))
        counters = hub.counters("run-1")
        self.assertEqual(counters["stations"], {"model": 1, "agents": 1})
        self.assertEqual(counters["agents"], {"agent-test": 1})
        self.assertEqual(counters["errors"], {"model": 1})

    def test_counters_for_unknown_run_are_empty(self) -> None:
        hub = MapHub()
        self.assertEqual(hub.counters("nope"), {"stations": {}, "agents": {}, "errors": {}})
        self.assertEqual(hub.budget("nope")["usedTokens"], 0)


class MapHubEnvTests(unittest.TestCase):
    def test_max_runs_from_env_evicts_the_oldest_run(self) -> None:
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"ASF_LIVE_MAP_MAX_RUNS": "2"}):
            hub = MapHub()
            hub.emit(make_event("run-1", 1))
            hub.emit(make_event("run-2", 1))
            hub.emit(make_event("run-3", 1))
            self.assertTrue(hub.has_run("run-1"))
            self.assertTrue(hub.has_run("run-2"))
            self.assertFalse(hub.has_run("run-3"))
            hub.mark_closed("run-1")
            hub.emit(make_event("run-4", 1))
        self.assertFalse(hub.has_run("run-1"))
        self.assertTrue(hub.has_run("run-2"))
        self.assertTrue(hub.has_run("run-4"))

    def test_closed_ttl_from_env_sweeps_a_closed_run(self) -> None:
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"ASF_LIVE_MAP_CLOSED_TTL_SECONDS": "0.05"}):
            hub = MapHub()
            hub.emit(make_event("run-1", 1))
            hub.mark_closed("run-1")
            time.sleep(0.06)
            hub.emit(make_event("run-2", 1))
        self.assertFalse(hub.has_run("run-1"))
        self.assertTrue(hub.has_run("run-2"))

    def test_invalid_env_values_fall_back_to_the_defaults(self) -> None:
        import os
        from unittest import mock

        env = {"ASF_LIVE_MAP_MAX_RUNS": "abc", "ASF_LIVE_MAP_CLOSED_TTL_SECONDS": "-3"}
        with mock.patch.dict(os.environ, env):
            hub = MapHub()
            for number in range(1, 4):
                hub.emit(make_event(f"run-{number}", 1))
        for number in range(1, 4):
            self.assertTrue(hub.has_run(f"run-{number}"))

    def test_late_event_for_rejected_or_evicted_run_does_not_recreate_history(self) -> None:
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"ASF_LIVE_MAP_MAX_RUNS": "2"}):
            hub = MapHub()
            hub.emit(make_event("run-1", 1, phase="start", status="running"))
            hub.emit(make_event("run-2", 1, phase="start", status="running"))
            hub.emit(make_event("run-3", 1, phase="start", status="running"))
            self.assertTrue(hub.has_run("run-1"))
            self.assertTrue(hub.has_run("run-2"))
            self.assertFalse(hub.has_run("run-3"))
            self.assertEqual(hub.rejection_reason("run-3"), "capacity")

            hub.mark_closed("run-1")
            hub.emit(make_event("run-4", 1, phase="start", status="running"))
            self.assertFalse(hub.has_run("run-1"))
            self.assertTrue(hub.has_run("run-4"))

            hub.mark_closed("run-4")
            hub.emit(make_event("run-1", 2, phase="end", status="ok"))
            hub.emit(make_event("run-3", 2, phase="end", status="ok"))
            self.assertFalse(hub.has_run("run-1"))
            self.assertFalse(hub.has_run("run-3"))
            self.assertEqual(hub.counters("run-1"), {"stations": {}, "agents": {}, "errors": {}})
            self.assertEqual(hub.snapshot("run-3"), ([], 0))

    def test_worker_late_event_does_not_recreate_evicted_or_rejected_run(self) -> None:
        import os
        from unittest import mock

        delivery = map_delivery._Delivery()
        delivery.registry.capacity = 2
        with (
            mock.patch.dict(os.environ, {"ASF_LIVE_MAP_MAX_RUNS": "2"}),
            mock.patch.object(map_delivery, "_delivery", delivery),
            mock.patch.object(map_delivery, "start_map_delivery"),
        ):
            hub = MapHub()
            for run_id in ("run-1", "run-2", "run-3"):
                map_delivery.submit_map_event(
                    hub, make_event(run_id, 1, phase="start", status="running")
                )
            for _ in range(3):
                evt = map_delivery._take_event()
                if evt is not None:
                    map_delivery._deliver_event(evt)
                    map_delivery._complete_event(evt)
            self.assertTrue(hub.has_run("run-1"))
            self.assertTrue(hub.has_run("run-2"))
            self.assertFalse(hub.has_run("run-3"))

            map_delivery.submit_map_event(hub, make_event("run-1", 2, type="run", status="ok"))
            evt = map_delivery._take_event()
            assert evt is not None
            map_delivery._deliver_event(evt)
            map_delivery._complete_event(evt)

            map_delivery.submit_map_event(
                hub, make_event("run-4", 1, phase="start", status="running")
            )
            evt = map_delivery._take_event()
            assert evt is not None
            map_delivery._deliver_event(evt)
            map_delivery._complete_event(evt)
            self.assertFalse(hub.has_run("run-1"))
            self.assertTrue(hub.has_run("run-4"))

            map_delivery.submit_map_event(hub, make_event("run-1", 3, phase="end", status="ok"))
            self.assertIsNone(map_delivery._take_event())
            self.assertFalse(hub.has_run("run-1"))

    def test_expired_rejection_admits_run_with_partial_flag(self) -> None:
        import os
        from unittest import mock

        env = {"ASF_LIVE_MAP_MAX_RUNS": "1", "ASF_LIVE_MAP_CLOSED_TTL_SECONDS": "0.05"}
        with mock.patch.dict(os.environ, env):
            hub = MapHub()
            hub.emit(make_event("run-1", 1, phase="start", status="running"))
            hub.emit(make_event("run-2", 1, phase="start", status="running"))
            self.assertFalse(hub.has_run("run-2"))
            hub.mark_closed("run-1")
            time.sleep(0.07)
            hub.emit(make_event("run-2", 2, phase="end", status="ok"))
            self.assertTrue(hub.has_run("run-2"))
            self.assertTrue(hub.is_partial("run-2"))
            self.assertTrue(hub.budget("run-2").get("partial"))


if __name__ == "__main__":
    unittest.main()
