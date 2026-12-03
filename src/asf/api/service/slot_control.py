"""Slot tracking, queue diagnostics, and test-step offloading (extracted from mixins)."""

from __future__ import annotations

import logging
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from weakref import WeakKeyDictionary

from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.ports import ConcurrentModificationError

_DEFAULT_SLOT_WARN_SECONDS = 1800.0
_logger = logging.getLogger("asf.api.drive")
_TRACKERS: WeakKeyDictionary[Any, SlotTracker] = WeakKeyDictionary()


@dataclass
class SlotTracker:
    """Tracks slot hold start times and offloaded test-pool runs."""

    drive_started_at: dict[str, datetime] = field(default_factory=dict)
    test_active: set[str] = field(default_factory=set)
    test_started_at: dict[str, datetime] = field(default_factory=dict)
    test_semaphore: threading.Semaphore | None = None
    slot_warn_seconds: float = _DEFAULT_SLOT_WARN_SECONDS


def _slots(service: Any) -> SlotTracker:
    tracker = _TRACKERS.get(service)
    if tracker is None:
        max_runs = max(1, int(getattr(service, "_max_concurrent_runs", 2)))
        warn_sec = float(getattr(service, "_slot_warn_seconds", _DEFAULT_SLOT_WARN_SECONDS))
        tracker = SlotTracker(
            test_semaphore=threading.Semaphore(max_runs),
            slot_warn_seconds=warn_sec,
        )
        _TRACKERS[service] = tracker
    return tracker


def is_run_driving(service: Any, run_id: str) -> bool:
    return run_id in service._drive_active or run_id in _slots(service).test_active


def has_active_test(service: Any) -> bool:
    return bool(_slots(service).test_active)


def record_drive_claimed(service: Any, run_id: str) -> None:
    slots = _slots(service)
    if slots is not None:
        slots.drive_started_at[run_id] = service._scheduler_clock()


def record_drive_released(service: Any, run_id: str) -> None:
    slots = _slots(service)
    if slots is not None:
        slots.drive_started_at.pop(run_id, None)


def is_test_or_queued(service: Any, run_id: str) -> bool:
    slots = _slots(service)
    in_test = slots is not None and run_id in slots.test_active
    return in_test or service._queue.position_of(run_id) is not None


def _active_activity(service: Any, run: WorkflowExecution | None, *, is_test: bool) -> str:
    if is_test:
        return "testing"
    if run is None:
        return "driving"
    agent = service._next_agent_type(run)
    state = getattr(run, "state", None)
    stage = None if state is None else state.stage
    if agent == "test" or stage == "TESTING":
        return "testing"
    if getattr(run, "in_flight", None) is not None:
        return "model"
    return "driving"


def active_slot_entry(
    service: Any,
    run_id: str,
    run: WorkflowExecution | None,
    *,
    is_test: bool = False,
) -> dict[str, Any]:
    """Build a slot-holder diagnostic entry for an active drive or test run."""
    slots = _slots(service)
    warn_sec = slots.slot_warn_seconds if slots is not None else _DEFAULT_SLOT_WARN_SECONDS
    started_at = None
    if slots is not None:
        started_map = slots.test_started_at if is_test else slots.drive_started_at
        started_at = started_map.get(run_id)
    held = (
        max(0.0, round((service._scheduler_clock() - started_at).total_seconds(), 1))
        if started_at is not None
        else 0.0
    )
    state = getattr(run, "state", None)
    return {
        "runId": run_id,
        "taskId": "" if run is None else run.task_id,
        "projectId": "" if run is None else run.project_id,
        "title": "" if run is None else service._task_title(run),
        "stage": None if state is None else state.stage,
        "agentType": service._next_agent_type(run),
        "activity": _active_activity(service, run, is_test=is_test),
        "heldSeconds": held,
        "longHeld": held > warn_sec,
    }


def build_queue_snapshot(service: Any) -> dict[str, Any]:
    """Return full queue + active slot-holder diagnostics."""
    runs = {run.id: run for run in service._runs()}
    slots = _slots(service)
    warn_sec = slots.slot_warn_seconds if slots is not None else _DEFAULT_SLOT_WARN_SECONDS
    with service._drive_condition:
        active_ids = list(service._drive_active)
        test_ids = list(slots.test_active) if slots is not None else []
    active = [active_slot_entry(service, rid, runs.get(rid), is_test=False) for rid in active_ids]
    test_active = [active_slot_entry(service, rid, runs.get(rid), is_test=True) for rid in test_ids]
    queued = [item for item in service._queue.snapshot() if service._worth_driving(runs, item)]
    warnings = [
        f"Run '{item['runId']}' has held a slot for {int(item['heldSeconds'])}s"
        for item in active
        if item.get("longHeld")
    ]
    return {
        "capacity": service._max_concurrent_runs,
        "active": active,
        "testActive": test_active,
        "queued": queued,
        "queuedCount": len(queued),
        "slotWarnSeconds": warn_sec,
        "warnings": warnings,
    }


def _active_summaries(service: Any) -> str:
    runs = {run.id: run for run in service._runs()}
    with service._drive_condition:
        active_ids = list(service._drive_active)
    if not active_ids:
        return ""
    parts: list[str] = []
    for run_id in active_ids:
        entry = active_slot_entry(service, run_id, runs.get(run_id), is_test=False)
        stage = entry.get("stage") or "unknown"
        held = int(entry.get("heldSeconds") or 0)
        parts.append(f"{run_id}/{stage}/{held}s")
    return ", ".join(parts)


def build_queue_waiting(service: Any, run: WorkflowExecution) -> dict[str, Any]:
    """Build waiting block for a run waiting in the admission queue."""
    entry = service._queue.entry(run.id)
    position = service._queue.position_of(run.id)
    running_desc = _active_summaries(service)
    running_suffix = f". Running: {running_desc}" if running_desc else ""
    if entry is None or position is None:
        return {
            "kind": "QUEUED",
            "since": service._scheduler_clock().isoformat(),
            "reason": f"Waiting for a free drive slot{running_suffix}",
            "retryAt": None,
            "budget": None,
            "suggestedActions": ["cancel"],
        }
    reason = (
        f"Waiting for a free drive slot (position {position}) in the {entry.lane} lane "
        f"({service._max_concurrent_runs} runs at a time){running_suffix}"
    )
    actions = ["cancel", "prioritize"] if position > 1 else ["cancel"]
    return {
        "kind": "QUEUED",
        "since": entry.enqueued_at.isoformat(),
        "reason": reason,
        "retryAt": None,
        "budget": None,
        "suggestedActions": actions,
    }


def waiting_running_or_stalled(
    service: Any,
    run: WorkflowExecution,
    status: str,
    waiting: dict[str, Any],
) -> dict[str, Any]:
    """Resolve waiting block for RUNNING runs (QUEUED vs STALLED vs STEP_RUNNING)."""
    from asf.api.service.status_fallback import waiting_fallthrough

    if status == "RUNNING" and service._queue.position_of(run.id) is not None:
        return build_queue_waiting(service, run)
    if service._is_stalled(run, status):
        stop_reason = (service._driver_info.get(run.id) or {}).get("lastStopReason")
        waiting["kind"] = "STALLED"
        waiting["suggestedActions"] = ["adopt", "cancel"]
        waiting["lastStopReason"] = stop_reason
        if stop_reason == "lost_race":
            waiting["reason"] = "Drive stopped: lost_race (run was modified by another writer)"
        else:
            waiting["reason"] = (
                "Step in flight longer than the watchdog limit"
                if run.in_flight is not None
                else "No drive is advancing this run"
            )
        return waiting
    waiting["kind"], waiting["suggestedActions"] = waiting_fallthrough(status)
    return waiting


def prioritize_queued_run(service: Any, run_id: str) -> dict[str, Any]:
    """Move a queued run to the head of the admission queue."""
    with service._drive_condition:
        if not service._queue.prioritize(run_id):
            raise ValueError(f"Run '{run_id}' is not currently queued")
    return build_queue_snapshot(service)


def maybe_handoff_test_step(service: Any, run_id: str, run: Any) -> bool:
    """Offload a test step to the dedicated test pool so the drive slot is freed."""
    slots = _slots(service)
    if slots is None:
        return False
    step = service._step_for_stage(run, run.state.stage)
    if step is None or step.agent_type != "test" or run.in_flight is not None:
        return False
    with service._drive_condition:
        if run_id in slots.test_active:
            return True
        slots.test_active.add(run_id)
        slots.test_started_at[run_id] = service._scheduler_clock()
    threading.Thread(
        target=_run_offloaded_test,
        args=(service, run_id),
        name=f"asf-test-pool-{run_id}",
        daemon=True,
    ).start()
    return True


def finalize_drive(
    service: Any,
    run_id: str,
    stop_reason: str | None,
    extra: tuple[str | None, int],
) -> None:
    """Record drive stop and flush observations unless offloaded to test pool."""
    if stop_reason == "test_offloaded":
        return
    stop_error, ticks = extra
    if stop_reason is not None:
        record = ticks > 0 or stop_reason in ("error", "lost_race", "cancelled")
        service._note_drive_stop(run_id, stop_reason, error_type=stop_error, record=record)
    with suppress(RuntimeError, ValueError):
        service._engine.flush_observations(run_id)
    service._sync_retry_schedule(run_id)
    service._notify_run_terminal(run_id)


def _finish_offloaded_test(service: Any, run_id: str, *, cancelled: bool) -> None:
    slots = _slots(service)
    should_resume = False
    service._invalidate_runs_cache()
    if not cancelled:
        cancelled = service._apply_requested_cancel(run_id)
    service._advance_split_chain(run_id)
    with suppress(Exception):
        run = service._engine.get(run_id)
        should_resume = not cancelled and service._workflow_status(run) in (
            "RUNNING",
            "AI_REVIEWING",
        )
    if should_resume:
        service._drive_in_background(run_id)
    with service._drive_condition:
        slots.test_active.discard(run_id)
        slots.test_started_at.pop(run_id, None)
        service._drive_condition.notify_all()


def _run_offloaded_test(service: Any, run_id: str) -> None:
    slots = _slots(service)
    sem = slots.test_semaphore
    if sem is None:
        return
    try:
        with sem:
            service._engine.tick(run_id)
            info = service._driver_info.setdefault(run_id, {})
            if service._clock is not None:
                info["lastTickAt"] = service._clock().isoformat()
    except ConcurrentModificationError:
        _logger.warning("Test offload for %s lost claim to another writer", run_id)
        service._note_drive_stop(run_id, "lost_race", record=True)
    except Exception:
        _logger.exception("Test offload failed unexpectedly for run %s", run_id)
    finally:
        _finish_offloaded_test(service, run_id, cancelled=False)
