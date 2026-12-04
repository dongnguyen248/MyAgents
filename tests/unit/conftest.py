from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest

from asf.common import map_delivery
from asf.models import map_tap
from asf.tools import changeset_observer
from tests.unit.map_delivery_helpers import wait_for_map_delivery


def _reset_active_map_hub() -> None:
    try:
        from asf.api.service.map_hub import set_active_map_hub
    except ImportError:
        return
    set_active_map_hub(None)


@pytest.fixture(autouse=True)
def isolate_map_delivery(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    is_map_test = request.node.path.name.startswith(("test_map_", "test_changeset_observer"))
    before_map_threads = {
        id(t) for t in threading.enumerate() if t.name.startswith("map-") and t.is_alive()
    }
    if is_map_test:
        monkeypatch.setattr(map_delivery, "_delivery", map_delivery._Delivery())
    if request.node.path.name.startswith("test_map_"):
        monkeypatch.setattr(map_tap, "_delivery_submit", map_delivery.submit_map_event)
    map_tap.set_default_map_tap(None)
    map_tap.set_default_map_clock(None)
    _reset_active_map_hub()
    try:
        yield
    finally:
        try:
            if is_map_test:
                wait_for_map_delivery()
        finally:
            if is_map_test:
                map_delivery.stop_map_delivery()
                changeset_observer.stop_diff_worker()
            map_tap.set_default_map_tap(None)
            map_tap.set_default_map_clock(None)
            _reset_active_map_hub()
    if is_map_test:
        leaked = [
            t.name
            for t in threading.enumerate()
            if t.name.startswith("map-") and t.is_alive() and id(t) not in before_map_threads
        ]
        assert not leaked, f"Leaked map threads: {leaked}"
