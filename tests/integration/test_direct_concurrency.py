from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.service.queue import LANE_NEW, Admission, QueueMixin, RunQueue

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


class _FakeService(QueueMixin):
    def __init__(self, runs: list[object], profiles: dict[str, dict[str, object]]) -> None:
        import threading

        self._queue = RunQueue(clock=lambda: NOW)
        self._drive_condition = threading.Condition()
        self._drive_active = set()
        self._drive_stopped = False
        self._drive_workers = []
        self._max_concurrent_runs = 4
        self._project_profiles = profiles
        self._all_runs = runs
        self._runs = lambda: list(self._all_runs)  # type: ignore[assignment]
        self._scheduler_clock = lambda: NOW  # type: ignore[assignment]

    def _workflow_status(self, run: object) -> str:
        return str(getattr(run, "status", "RUNNING"))


def _fake_run(
    run_id: str,
    project_id: str,
    *,
    stage: str = "IMPLEMENTING",
    status: str = "RUNNING",
    delivery: str = "direct-push",
) -> object:
    return SimpleNamespace(
        id=run_id,
        task_id=f"t-{run_id}",
        project_id=project_id,
        state=SimpleNamespace(stage=stage),
        status=status,
        context={"deliveryMode": delivery},
        results=[],
        artifact_history={},
    )


def test_exclusive_project_blocks_second_run_while_first_is_escalated_or_paused() -> None:
    run_a1 = _fake_run("a1", "proj-a", stage="TEST_ESCALATED", status="ESCALATED")
    run_a2 = _fake_run("a2", "proj-a", stage="IMPLEMENTING", status="RUNNING")
    run_b1 = _fake_run("b1", "proj-b", stage="IMPLEMENTING", status="RUNNING")
    svc = _FakeService(
        [run_a1, run_a2, run_b1],
        {
            "proj-a": {"repository": {"workspaceMode": "direct"}},
            "proj-b": {"repository": {"workspaceMode": "direct"}},
        },
    )
    svc._queue.push("a2", Admission(project_id="proj-a", lane=LANE_NEW, exclusive_project=True))
    svc._queue.push("b1", Admission(project_id="proj-b", lane=LANE_NEW, exclusive_project=True))

    busy = svc._busy_exclusive_projects()
    assert "proj-a" in busy
    assert "proj-b" not in busy

    claimed = svc._queue.pop_ready(lambda e: svc._is_entry_claimable(e, busy))
    assert claimed is not None
    assert claimed.run_id == "b1"
    assert svc._queue.contains("a2")
