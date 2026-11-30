"""Admission queue: order, lanes and what the operator sees.

Two layers are covered. The queue itself is pure (no threads, no
engine), so its ordering rules are asserted directly. The service
tests then pin the behaviour an operator cares about: a burst of
tasks beyond the drive capacity reports QUEUED with a position, work
in progress (an approved gate, a rework round-trip) goes ahead of
fresh tasks, and cancelling a waiting task frees its place.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

from asf.api.service.queue import LANE_NEW, LANE_RESUME, RunQueue
from tests.unit.test_api_service import build_service

NOW = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)


def _wait_until(predicate, timeout: float = 10.0) -> None:
    """Poll until ``predicate`` holds (queue dispatch is asynchronous)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not met in time")


def _requirement(text: str) -> dict[str, dict[str, str]]:
    return {"spec": {"requirement": text}}


# ----------------------------------------------------------------------
# the queue itself
# ----------------------------------------------------------------------


def test_queue_dispatches_fifo_and_resume_lane_first() -> None:
    queue = RunQueue(clock=lambda: NOW)
    queue.push("new-1", lane=LANE_NEW)
    queue.push("new-2", lane=LANE_NEW)
    queue.push("resume-1", lane=LANE_RESUME)

    assert [entry.run_id for entry in queue.ordered()] == ["resume-1", "new-1", "new-2"]
    assert queue.position_of("resume-1") == 1
    assert queue.position_of("new-2") == 3

    popped = [queue.pop_ready().run_id, queue.pop_ready().run_id, queue.pop_ready().run_id]
    assert popped == ["resume-1", "new-1", "new-2"]
    assert len(queue) == 0
    assert queue.pop_ready() is None


def test_requeue_keeps_the_place_and_can_only_upgrade_the_lane() -> None:
    queue = RunQueue(clock=lambda: NOW)
    queue.push("run-a", lane=LANE_NEW)
    queue.push("run-b", lane=LANE_NEW)
    queue.push("run-a", lane=LANE_RESUME, reason="rework", note="Sent back for rework")

    # The second push refreshed the entry without moving it: a lost
    # wake-up or an adoption sweep must not cost a run its position.
    assert [entry.run_id for entry in queue.ordered()] == ["run-a", "run-b"]
    entry = queue.entry("run-a")
    assert entry is not None
    assert entry.lane == LANE_RESUME
    assert entry.reason == "rework"
    assert entry.note == "Sent back for rework"
    assert entry.pushed_again == 1

    # A stale "new" push never demotes a resume entry.
    queue.push("run-a", lane=LANE_NEW)
    assert queue.entry("run-a").lane == LANE_RESUME


def test_pop_ready_skips_entries_that_cannot_start() -> None:
    queue = RunQueue(clock=lambda: NOW)
    queue.push("blocked", lane=LANE_RESUME)
    queue.push("free", lane=LANE_NEW)

    entry = queue.pop_ready(lambda candidate: candidate.run_id != "blocked")

    assert entry is not None and entry.run_id == "free"
    assert queue.contains("blocked") is True


def test_snapshot_reports_position_lane_and_waiting_time() -> None:
    queue = RunQueue(clock=lambda: NOW - timedelta(seconds=30))
    queue.push("run-a", task_id="task-a", project_id="proj-1", agent_type="spec")
    queue.push("run-b", lane=LANE_RESUME, reason="rework", agent_type="implement")
    queue.remove("nope")

    snapshot = RunQueue.snapshot(queue)

    assert [item["runId"] for item in snapshot] == ["run-b", "run-a"]
    first = snapshot[0]
    assert first["position"] == 1
    assert first["lane"] == LANE_RESUME
    assert first["reason"] == "rework"
    assert first["agentType"] == "implement"
    assert first["waitingSeconds"] is not None and first["waitingSeconds"] >= 0
    assert snapshot[1]["taskId"] == "task-a"
    assert snapshot[1]["note"] is None


def test_remove_reports_whether_the_run_was_queued() -> None:
    queue = RunQueue(clock=lambda: NOW)
    queue.push("run-a")
    assert queue.remove("run-a") is True
    assert queue.remove("run-a") is False
    assert queue.position_of("run-a") is None


# ----------------------------------------------------------------------
# the service: admission, dispatch order and the queue view
# ----------------------------------------------------------------------


def _service(capacity: int = 1):
    """A service with a chosen drive capacity and no fake drive yet."""
    service, _metrics = build_service()
    service._max_concurrent_runs = capacity
    return service


def _block_drives(service, gate: threading.Event, order: list[str]) -> None:
    """Makes every drive park on ``gate`` so slots stay occupied."""

    def drive(run_id: str) -> None:
        order.append(run_id)
        gate.wait(timeout=10)

    service._drive = drive  # type: ignore[method-assign]


def _blocking_service(capacity: int = 1):
    """A service whose drives park on a gate, so slots stay occupied."""
    service = _service(capacity)
    gate = threading.Event()
    order: list[str] = []
    _block_drives(service, gate, order)
    return service, gate, order


def test_tasks_beyond_capacity_report_queued_with_a_position() -> None:
    service, gate, order = _blocking_service(1)
    first = service.start_run("task-a", "proj-1", inputs=_requirement("First"))
    _wait_until(lambda: order == [first.id])

    second = service.start_run("task-b", "proj-1", inputs=_requirement("Second"))
    third = service.start_run("task-c", "proj-1", inputs=_requirement("Third"))

    snapshot = service.list_queue()
    assert snapshot["capacity"] == 1
    assert [entry["runId"] for entry in snapshot["active"]] == [first.id]
    assert [entry["runId"] for entry in snapshot["queued"]] == [second.id, third.id]
    assert [entry["position"] for entry in snapshot["queued"]] == [1, 2]
    # The dispatch hint names the agent the run's first step occupies.
    assert snapshot["queued"][0]["agentType"] == "spec"

    view = service.get_workflow(second.id)
    assert view is not None
    assert view["status"] == "QUEUED"
    assert view["queue"]["position"] == 1
    assert view["queue"]["lane"] == LANE_NEW
    assert view["queue"]["state"] == "QUEUED"
    assert view["waiting"]["kind"] == "QUEUED"
    # The task list reports the same state, so no surface calls a
    # waiting task "NEW" or claims it is implementing.
    tasks = {task["id"]: task for task in service.list_tasks()}
    assert tasks["task-b"]["status"] == "QUEUED"

    gate.set()
    service.wait_for_drives(timeout=10)
    # Registration order is dispatch order when nothing jumps the queue.
    assert order == [first.id, second.id, third.id]
    assert service.list_queue()["queued"] == []


def test_rework_outranks_freshly_registered_tasks() -> None:
    service, gate, order = _blocking_service(1)
    running = service.start_run("task-a", "proj-1", inputs=_requirement("Running"))
    _wait_until(lambda: order == [running.id])
    older = service.start_run("task-b", "proj-1", inputs=_requirement("Older"))
    newer = service.start_run("task-c", "proj-1", inputs=_requirement("Newer"))

    # A run coming back from review jumps ahead of both, even though it
    # was registered last.
    rework = service.start_run("task-d", "proj-1", inputs=_requirement("Rework"))
    service._drive_in_background(
        rework.id, lane=LANE_RESUME, reason="rework", note="Sent back for rework"
    )

    assert [entry["runId"] for entry in service.list_queue()["queued"]] == [
        rework.id,
        older.id,
        newer.id,
    ]
    assert service.get_workflow(rework.id)["queue"]["reason"] == "rework"

    gate.set()
    service.wait_for_drives(timeout=10)
    assert order == [running.id, rework.id, older.id, newer.id]


def test_a_decided_review_requeues_in_the_resume_lane() -> None:
    service = _service(1)
    # Park a run at its spec gate with the real drive, then take the
    # slot with a run that blocks, so the decided gate has to queue.
    parked = service.start_run("task-parked", "proj-1", inputs=_requirement("Parked"))
    service.wait_for_drives(timeout=10)
    assert service.get_workflow(parked.id)["status"] == "WAITING_APPROVAL"
    gate, order = threading.Event(), []
    _block_drives(service, gate, order)

    blocker = service.start_run("task-blocker", "proj-1", inputs=_requirement("Blocker"))
    _wait_until(lambda: order == [blocker.id])
    fresh = service.start_run("task-fresh", "proj-1", inputs=_requirement("Fresh"))
    assert [entry["runId"] for entry in service.list_queue()["queued"]] == [fresh.id]

    approval = next(item for item in service.list_approvals() if item["workflowId"] == parked.id)
    service.decide_approval(approval["id"], decision="REQUEST_CHANGES", comment="Needs work")

    queued = service.list_queue()["queued"]
    assert queued[0]["runId"] == parked.id
    assert queued[0]["lane"] == LANE_RESUME
    assert queued[0]["reason"] == "rework"

    gate.set()
    service.wait_for_drives(timeout=10)
    # The rework continues before the fresh task starts.
    assert order[:2] == [blocker.id, parked.id]


def test_cancelling_a_waiting_task_frees_its_place() -> None:
    service, gate, order = _blocking_service(1)
    running = service.start_run("task-a", "proj-1", inputs=_requirement("Running"))
    _wait_until(lambda: order == [running.id])
    waiting = service.start_run("task-b", "proj-1", inputs=_requirement("Waiting"))
    assert service._queue.contains(waiting.id) is True

    cancelled = service.cancel_run(waiting.id)

    assert cancelled is not None and cancelled["status"] == "CANCELLED"
    assert service._queue.contains(waiting.id) is False
    gate.set()
    service.wait_for_drives(timeout=10)
    # It never occupied a slot.
    assert order == [running.id]


def test_start_runs_registers_a_batch_in_one_call() -> None:
    service, gate, order = _blocking_service(1)
    runs = service.start_runs(
        [
            {"taskId": "bulk-1", "projectId": "proj-1", "inputs": _requirement("One")},
            {"taskId": "bulk-2", "projectId": "proj-1", "inputs": _requirement("Two")},
            {"taskId": "bulk-3", "projectId": "proj-1", "inputs": _requirement("Three")},
        ]
    )

    assert [run.task_id for run in runs] == ["bulk-1", "bulk-2", "bulk-3"]
    queued = service.list_queue()["queued"]
    assert len(queued) + len(service.list_queue()["active"]) == 3
    assert all(entry["taskId"].startswith("bulk-") for entry in queued)

    gate.set()
    service.wait_for_drives(timeout=10)
    assert sorted(order) == sorted(run.id for run in runs)


def test_a_driving_run_is_never_also_queued() -> None:
    """Work in progress holds its slot: review/fix rounds are not re-queued."""
    service, gate, order = _blocking_service(1)
    running = service.start_run("task-a", "proj-1", inputs=_requirement("Running"))
    _wait_until(lambda: order == [running.id])

    assert service._queue.contains(running.id) is False
    assert service.queue_view(running.id) is None
    assert service.is_waiting_for_slot(running.id) is False

    gate.set()
    service.wait_for_drives(timeout=10)


def test_a_run_with_artifacts_resumes_in_the_resume_lane() -> None:
    service, _metrics = build_service()
    run = service.start_run("task-a", "proj-1", inputs=_requirement("Parked"))
    service.wait_for_drives(timeout=10)
    parked = service._engine.get(run.id)
    assert parked.results or parked.artifact_history, "the spec step should have produced work"

    # Re-driving it (as an approval would) lands it in the resume lane.
    assert service._lane_for(parked) == LANE_RESUME
