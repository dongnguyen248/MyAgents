from __future__ import annotations

import time

from asf.common import map_delivery


def wait_for_map_delivery(timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    delivery = map_delivery._delivery
    while time.monotonic() < deadline:
        with delivery.lock:
            idle = not delivery.events and delivery.flight.run_id is None
        if idle:
            return
        time.sleep(0.005)
    raise AssertionError("map delivery did not become idle")
