"""Deterministic tests for atomic manual tick claim (NHÓM 1 / Commit A)."""

from __future__ import annotations

import threading
from typing import Any

from tests.unit.test_api_service import build_service


def _start_queued_run(service: Any) -> Any:
    service._max_concurrent_runs = 1
    run = service._engine.start(
        task_id="task-1",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Build a calculator"}},
    )
    service.track(run.id)
    with service._drive_condition:
        service._drive_active.add("blocker-run")
    service._drive_in_background(run.id)
    assert service._queue.contains(run.id)
    return run


def test_tick_run_does_not_race_with_queued_worker_claim() -> None:
    service, _metrics = build_service()
    run = _start_queued_run(service)
    orig_prepare = service._engine._prepare_dispatch
    concurrent_hits = 0

    def _guarded_prepare(claimed_run: Any) -> Any:
        nonlocal concurrent_hits
        if claimed_run.id == run.id:
            with service._drive_condition:
                service._drive_active.discard("blocker-run")
                service._drive_condition.notify_all()
            if len(service._engine._active) > 1:
                concurrent_hits += 1
        return orig_prepare(claimed_run)

    service._engine._prepare_dispatch = _guarded_prepare  # type: ignore[method-assign]
    view = service.tick_run(run.id)
    service.wait_for_drives(timeout=2.0)
    assert view is not None and view["status"] == "WAITING_APPROVAL"
    assert concurrent_hits == 0


def test_manual_tick_requeues_once_without_duplicate() -> None:
    service, _metrics = build_service()
    run = _start_queued_run(service)
    requeued: list[str] = []
    orig_drive_bg = service._drive_in_background

    def _spy_drive_bg(run_id: str) -> None:
        requeued.append(run_id)
        orig_drive_bg(run_id)

    service._drive_in_background = _spy_drive_bg  # type: ignore[method-assign]
    try:
        service.tick_run(run.id)
    finally:
        with service._drive_condition:
            service._drive_active.discard("blocker-run")
            service._drive_condition.notify_all()
        service.wait_for_drives(timeout=2.0)

    assert requeued == [run.id]
    assert service._queue.position_of(run.id) is None


def test_cancel_requested_during_manual_tick_is_applied() -> None:
    service, _metrics = build_service()
    run = service._engine.start(
        task_id="task-1",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Build a calculator"}},
    )
    service.track(run.id)
    orig_prepare = service._engine._prepare_dispatch

    def _request_cancel_mid_tick(claimed_run: Any) -> Any:
        if claimed_run.id == run.id:
            service._cancel_requested.add(run.id)
        return orig_prepare(claimed_run)

    service._engine._prepare_dispatch = _request_cancel_mid_tick  # type: ignore[method-assign]
    service.tick_run(run.id)
    assert service._engine.get(run.id).state.stage == "CANCELLED"


def test_manual_tick_waits_for_active_drive_no_concurrent_tick() -> None:
    service, _metrics = build_service()
    run = service._engine.start(
        task_id="task-1",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Build a calculator"}},
    )
    service.track(run.id)
    worker_started = threading.Event()
    release_worker = threading.Event()
    orig_prepare = service._engine._prepare_dispatch
    active_ticks = 0
    max_concurrent = 0
    paused = False

    def _tracked_prepare(claimed_run: Any) -> Any:
        nonlocal active_ticks, max_concurrent, paused
        if claimed_run.id == run.id:
            active_ticks += 1
            max_concurrent = max(max_concurrent, active_ticks)
            if not paused:
                paused = True
                worker_started.set()
                assert release_worker.wait(timeout=2.0)
            active_ticks -= 1
        return orig_prepare(claimed_run)

    service._engine._prepare_dispatch = _tracked_prepare  # type: ignore[method-assign]
    service._drive_in_background(run.id)
    assert worker_started.wait(timeout=2.0)
    t = threading.Thread(target=lambda: service.tick_run(run.id))
    t.start()
    release_worker.set()
    t.join(timeout=2.0)
    assert not t.is_alive()
    service.wait_for_drives(timeout=2.0)
    assert max_concurrent == 1


def test_split_chain_advances_after_manual_tick_completes_part() -> None:
    service, _metrics = build_service()
    advanced: list[str] = []
    orig_advance = service._advance_split_chain

    def _spy_advance(run_id: str) -> None:
        advanced.append(run_id)
        orig_advance(run_id)

    service._advance_split_chain = _spy_advance  # type: ignore[method-assign]
    run = service._engine.start(
        task_id="task-1",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Build a calculator"}},
    )
    service.track(run.id)
    service.tick_run(run.id)
    assert advanced == [run.id]
