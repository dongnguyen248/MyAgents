"""Admission queue for runs that are waiting on a drive slot.

The drive pool is deliberately bounded (``execution.maxConcurrentRuns``)
so a burst of tasks cannot swamp the model gateway or a project's
workspace. Bounding implies *waiting*, and waiting needs an order: with
a bare deque the run a worker picked next depended on the order threads
happened to enqueue, and a run that only needed one more drive — after an
approval was decided, a retry came due, or an escalation was cleared —
rejoined behind every fresh task in the backlog.

This queue keeps two lanes:

``resume``
    A run that already produced work and needs another drive. Work in
    progress goes first, so a review round-trip that hands a task back
    for rework never waits behind newly registered tasks.
``new``
    A run that has not produced anything yet.

Within a lane the order is FIFO by the moment the run was *first*
queued. Re-queueing a run that is still waiting keeps its place: a lost
wake-up, an adoption sweep or a duplicate push must not cost the run its
position. A run that leaves the queue (cancelled) and comes back later
gets a fresh tail position, exactly like a new arrival.

The queue is thread-safe on its own, and the driver additionally calls
it while holding its condition, which is what keeps "pop an entry" and
"count the active drives" one atomic decision.
"""

from __future__ import annotations

import functools
import itertools
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from asf.api.service.queue_policy import (
    busy_exclusive_projects,
    is_exclusive_run,
    priority_of_run,
    priority_rank,
)
from asf.common.constants.workflow import DEFAULT_TASK_PRIORITY, QUEUE_REASON_WORKSPACE_BUSY

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator
    from asf.orchestrator.execution import WorkflowExecution
    from asf.workflow.definition import WorkflowStepDef

__all__ = ["LANE_NEW", "LANE_RESUME", "Admission", "QueueEntry", "QueueMixin", "RunQueue"]

LANE_NEW = "new"
LANE_RESUME = "resume"

_LANE_RANK = {LANE_RESUME: 0, LANE_NEW: 1}

#: Statuses of a run that will never ask for a slot again: its entry is stale.
_UNCLAIMABLE = frozenset({"COMPLETED", "FAILED", "CANCELLED", "BLOCKED", "PAUSED"})


@dataclass(frozen=True)
class Admission:
    """What a caller knows about a run that wants a drive slot."""

    task_id: str = ""
    project_id: str = ""
    lane: str = LANE_NEW
    priority: str = DEFAULT_TASK_PRIORITY
    exclusive_project: bool = False
    reason: str = "capacity"
    agent_type: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class QueueEntry:
    """One run waiting for a drive slot."""

    run_id: str
    task_id: str
    project_id: str
    lane: str
    #: Why the run is waiting, in operator terms (``capacity`` or ``rework``).
    reason: str
    #: The agent the run's next step will occupy, for the dispatch hint.
    agent_type: str | None
    #: Free-text note surfaced next to the entry (e.g. "review sent it back").
    note: str | None
    enqueued_at: datetime
    sequence: int
    priority: str = DEFAULT_TASK_PRIORITY
    exclusive_project: bool = False
    #: Re-queue attempts while it waited (diagnostics only).
    pushed_again: int = 0

    @property
    def sort_key(self) -> tuple[int, int, int]:
        return (
            _LANE_RANK.get(self.lane, len(_LANE_RANK)),
            priority_rank(self.priority),
            self.sequence,
        )

    def to_contract(self, position: int, now: datetime | None = None) -> dict:
        """Dashboard shape: identity, lane, position and how long it waited."""
        waited = (now - self.enqueued_at).total_seconds() if now is not None else None
        return {
            "runId": self.run_id,
            "taskId": self.task_id,
            "projectId": self.project_id,
            "lane": self.lane,
            "priority": self.priority,
            "exclusiveProject": self.exclusive_project,
            "reason": self.reason,
            "agentType": self.agent_type,
            "note": self.note,
            "position": position,
            "enqueuedAt": self.enqueued_at.isoformat(),
            "waitingSeconds": None if waited is None else max(0.0, waited),
        }


class RunQueue:
    """FIFO queue with a resume lane in front of the new-work lane."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, QueueEntry] = {}
        self._sequence = itertools.count()

    def push(self, run_id: str, admission: Admission | None = None) -> QueueEntry:
        """Queues ``run_id``, or refreshes the entry it already has."""
        admitted = admission or Admission()
        with self._lock:
            existing = self._entries.get(run_id)
            if existing is None:
                entry = self._fresh(run_id, admitted)
            else:
                entry = _refresh(existing, admitted)
            self._entries[run_id] = entry
            return entry

    def _fresh(self, run_id: str, admission: Admission) -> QueueEntry:
        return QueueEntry(
            run_id=run_id,
            task_id=admission.task_id,
            project_id=admission.project_id,
            lane=admission.lane,
            reason=admission.reason,
            agent_type=admission.agent_type,
            note=admission.note,
            enqueued_at=self._now(),
            sequence=next(self._sequence),
            priority=admission.priority,
            exclusive_project=admission.exclusive_project,
        )

    def remove(self, run_id: str) -> bool:
        with self._lock:
            return self._entries.pop(run_id, None) is not None

    def prioritize(self, run_id: str) -> bool:
        """Promote a queued run to the front of the resume lane."""
        with self._lock:
            entry = self._entries.get(run_id)
            if entry is None:
                return False
            min_seq = min((e.sequence for e in self._entries.values()), default=entry.sequence)
            self._entries[run_id] = replace(entry, lane=LANE_RESUME, sequence=min_seq - 1)
            return True

    def pop_ready(self, ready: Callable[[QueueEntry], bool] | None = None) -> QueueEntry | None:
        """Removes and returns the first entry ``ready`` accepts (lane order)."""
        with self._lock:
            for entry in self._ordered():
                if ready is not None and not ready(entry):
                    continue
                del self._entries[entry.run_id]
                return entry
            return None

    def entry(self, run_id: str) -> QueueEntry | None:
        with self._lock:
            return self._entries.get(run_id)

    def contains(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._entries

    def position_of(self, run_id: str) -> int | None:
        """1-based place in the dispatch order (None when not queued)."""
        with self._lock:
            for index, entry in enumerate(self._ordered(), start=1):
                if entry.run_id == run_id:
                    return index
            return None

    def ordered(self) -> list[QueueEntry]:
        """The queue in dispatch order (copy)."""
        with self._lock:
            return self._ordered()

    def snapshot(self) -> list[dict]:
        """Every entry with its position, for the dashboard."""
        with self._lock:
            now = self._now()
            return [
                entry.to_contract(position, now)
                for position, entry in enumerate(self._ordered(), start=1)
            ]

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def _ordered(self) -> list[QueueEntry]:
        return sorted(self._entries.values(), key=lambda entry: entry.sort_key)

    def _now(self) -> datetime:
        if self._clock is not None:
            return self._clock()
        from datetime import UTC

        return datetime.now(UTC)


def _better_lane(current: str, new: str) -> str:
    """Resume outranks new; an unknown lane never demotes a known one."""
    if _LANE_RANK.get(new, 1) < _LANE_RANK.get(current, 1):
        return new
    return current


def _refresh(existing: QueueEntry, admission: Admission) -> QueueEntry:
    """Refresh a waiting entry without moving it.

    The original sequence and enqueue time win, so a duplicate push (a
    lost wake-up, an adoption sweep) never costs the run its place; only
    the lane can improve, new -> resume.
    """
    return replace(
        existing,
        lane=_better_lane(existing.lane, admission.lane),
        reason=admission.reason,
        agent_type=admission.agent_type or existing.agent_type,
        note=admission.note or existing.note,
        task_id=admission.task_id or existing.task_id,
        project_id=admission.project_id or existing.project_id,
        priority=admission.priority or existing.priority,
        exclusive_project=existing.exclusive_project or admission.exclusive_project,
        pushed_again=existing.pushed_again + 1,
    )


class QueueMixin:
    """What the service exposes about admission: who drives, who waits.

    Registration (``start_runs``), the drive-pool claim and the queue
    readers live together here so the run-control and query mixins only
    ask "does this run wait, and why" instead of owning the mechanics.
    """

    _queue: RunQueue
    _drive_condition: threading.Condition
    _drive_active: set[str]
    _drive_stopped: bool
    _drive_workers: list[threading.Thread]
    _max_concurrent_runs: int
    _engine: Orchestrator
    _scheduler_clock: Callable[[], datetime]
    _runs: Callable[[], list[WorkflowExecution]]
    _step_for_stage: Callable[[WorkflowExecution, str], WorkflowStepDef | None]
    _ensure_drive_workers_locked: Callable[[], None]
    _waiting: Callable[[WorkflowExecution, str], dict[str, Any]]
    _workflow_status: Callable[[WorkflowExecution], str]
    _task_status: Callable[[WorkflowExecution], str]
    start_run: Callable[..., WorkflowExecution]

    def _drive_in_background(self, run_id: str) -> None:
        """Admits a run for driving (coalesced per run, ordered by the queue).

        Beyond the pool's capacity the run waits in the admission queue
        instead of piling up threads. A run that is already being driven is
        left alone; a run that is already waiting keeps its position but may
        move to the resume lane, which is how a decided approval, a cleared
        escalation or a review that sent the task back for rework gets ahead
        of the fresh backlog.
        """
        admission = self._admission_for(self._run_quietly(run_id))
        with self._drive_condition:
            if self._drive_stopped or run_id in self._drive_active:
                return
            self._queue.push(run_id, admission)
            self._ensure_drive_workers_locked()
            self._drive_condition.notify_all()

    def _admission_for(self, run: WorkflowExecution | None) -> Admission:
        """Every admission: identity, lane, why it waits, who it waits for.

        A run carrying review feedback is labelled as rework, so the queue
        reads "review sent it back" rather than a generic resume.
        """
        lane = self._lane_for(run)
        rework = run is not None and bool(run.feedback)
        reason = "rework" if rework else ("resume" if lane == LANE_RESUME else "capacity")
        profiles = getattr(self, "_project_profiles", {})
        exclusive = is_exclusive_run(run, profiles)
        if exclusive and str(getattr(run, "project_id", "")) in self._busy_exclusive_projects():
            reason = QUEUE_REASON_WORKSPACE_BUSY
        return Admission(
            task_id=str(getattr(run, "task_id", "") or ""),
            project_id=str(getattr(run, "project_id", "") or ""),
            lane=lane,
            priority=priority_of_run(run),
            exclusive_project=exclusive,
            reason=reason,
            agent_type=self._next_agent_type(run),
        )

    @staticmethod
    def _task_title(run: WorkflowExecution) -> str:
        title = run.context.get("title") if isinstance(run.context, Mapping) else None
        return title if isinstance(title, str) and title else run.task_id

    def _admission_fields(self, run: WorkflowExecution, status: str) -> dict[str, Any]:
        """The two admission fields of a workflow view: waiting and queue."""
        return {"waiting": self._waiting_block(run, status), "queue": self.queue_view(run.id)}

    def _waiting_block(self, run: WorkflowExecution, status: str) -> dict[str, Any]:
        """The waiting block for a run: the queue's own, or the stage's."""
        if status == "QUEUED":
            return self._queue_waiting(run)
        return self._waiting(run, status)

    def _display_status(self, run: WorkflowExecution) -> str:
        """The status a view shows: QUEUED while it waits, else the real one."""
        return self._queued_status(run) or self._workflow_status(run)

    def _display_task_status(self, run: WorkflowExecution) -> str:
        """The task's status, QUEUED while the run waits for a slot."""
        return self._queued_status(run) or self._task_status(run)

    def _queued_status(self, run: WorkflowExecution) -> str | None:
        """``QUEUED`` while the run waits for a slot, else None.

        Views ask this first: a run that was admitted but never drove is
        not RUNNING, and naming the stage it will start at would imply
        work in progress.
        """
        if self._workflow_status(run) in _UNCLAIMABLE:
            return None
        return "QUEUED" if self.is_waiting_for_slot(run.id) else None

    def start_runs(self, payloads: Sequence[Mapping[str, Any]]) -> list[WorkflowExecution]:
        """Registers many runs at once; the queue decides what starts first.

        Registering is not starting: each run is created and admitted to
        the drive queue, and only ``maxConcurrentRuns`` of them get a
        slot immediately — the rest wait their turn, in registration
        order, and start as drives finish.
        """
        started: list[WorkflowExecution] = []
        for payload in payloads:
            task_id = str(payload.get("taskId") or "").strip()
            project_id = str(payload.get("projectId") or "").strip()
            if not task_id or not project_id:
                raise ValueError("Every run needs a taskId and a projectId")
            started.append(
                self.start_run(
                    task_id,
                    project_id,
                    inputs=payload.get("inputs"),
                    context=payload.get("context"),
                )
            )
        return started

    def queued_ids(self) -> set[str]:
        """Runs currently waiting for a drive slot."""
        return {entry.run_id for entry in self._queue.ordered()}

    def queue_position(self, run_id: str) -> int | None:
        """1-based place of a waiting run in the dispatch order."""
        return self._queue.position_of(run_id)

    def is_waiting_for_slot(self, run_id: str) -> bool:
        """True when the run is queued *and* nothing could start it yet.

        The head of the queue is only really waiting when every slot is
        taken: with a free slot a worker claims it within a scheduling
        tick, and reporting that instant as QUEUED would make a run look
        parked when it is about to move.
        """
        if self._queue.position_of(run_id) is None:
            return False
        if self._queue.position_of(run_id) != 1:
            return True
        with self._drive_condition:
            return len(self._drive_active) >= self._max_concurrent_runs

    def queue_view(self, run_id: str) -> dict[str, Any] | None:
        """The run's queue block for the workflow view (None when driving/done)."""
        entry = self._queue.entry(run_id)
        position = self._queue.position_of(run_id)
        if entry is None or position is None:
            return None
        view = entry.to_contract(position, self._scheduler_clock())
        view["state"] = "QUEUED" if self.is_waiting_for_slot(run_id) else "DISPATCHED"
        return view

    def list_queue(self) -> dict[str, Any]:
        """The whole admission queue: capacity, what is driving, what waits."""
        from asf.api.service.slot_control import build_queue_snapshot

        return build_queue_snapshot(self)

    def prioritize_queued_run(self, run_id: str) -> dict[str, Any]:
        """Move a queued run to the head of the admission queue."""
        from asf.api.service.slot_control import prioritize_queued_run

        return prioritize_queued_run(self, run_id)

    def _worth_driving(
        self, runs: Mapping[str, WorkflowExecution], item: Mapping[str, Any]
    ) -> bool:
        """False for an entry whose run was cancelled or paused.

        The pool drops such an entry when it pops it (the drive is a no-op),
        but the views should not call that run "queued" in the meantime.
        Called without the drive condition held: deciding this reads the run.
        """
        run = runs.get(str(item.get("runId")))
        return run is None or self._workflow_status(run) not in _UNCLAIMABLE

    def _queue_waiting(self, run: WorkflowExecution) -> dict[str, Any]:
        """The waiting block for a run that has not been handed a slot."""
        from asf.api.service.slot_control import build_queue_waiting

        return build_queue_waiting(self, run)

    def _active_entry(
        self,
        run_id: str,
        run: WorkflowExecution | None,
        *,
        is_test: bool = False,
    ) -> dict[str, Any]:
        from asf.api.service.slot_control import active_slot_entry

        return active_slot_entry(self, run_id, run, is_test=is_test)

    def _release_slot(self, run_id: str) -> None:
        """Drops a run from the queue and lets the next task claim the slot."""
        with self._drive_condition:
            self._queue.remove(run_id)
            self._drive_condition.notify_all()

    def _run_quietly(self, run_id: str) -> WorkflowExecution | None:
        """The run, or None when the engine cannot produce it right now."""
        try:
            return self._engine.get(run_id)
        except Exception:
            return None

    def _lane_for(self, run: WorkflowExecution | None) -> str:
        """Resume lane for a run that already produced something, else new.

        A run parked at an approval gate, waiting out a retry or coming
        back from a review has artifacts, so it is work in progress and
        outranks the fresh backlog.
        """
        if run is None:
            return LANE_NEW
        if run.results or run.artifact_history:
            return LANE_RESUME
        return LANE_NEW

    def _next_agent_type(self, run: WorkflowExecution | None) -> str | None:
        """The agent the run's next step will occupy (dispatch hint)."""
        if run is None:
            return None
        try:
            step = self._step_for_stage(run, run.state.stage)
        except Exception:
            return None
        return None if step is None else step.agent_type

    def _busy_exclusive_projects(self) -> set[str]:
        profiles = getattr(self, "_project_profiles", {})
        return busy_exclusive_projects(
            self._runs(),
            set(self._drive_active),
            self.queued_ids(),
            profiles,
        )

    @staticmethod
    def _is_entry_claimable(entry: QueueEntry, busy_projects: set[str]) -> bool:
        return not (entry.exclusive_project and entry.project_id in busy_projects)

    def _claim_locked(self) -> str | None:
        """Waits for a slot, then claims the queue head for this worker.

        Called with the drive condition held: counting the active drives
        and popping the queue head must be one decision, or two workers
        could both see a free slot. Returns None only when the pool is
        shutting down.
        """
        while True:
            if self._drive_stopped and not self._queue:
                return None
            if len(self._drive_active) < self._max_concurrent_runs:
                busy = self._busy_exclusive_projects()
                entry = self._queue.pop_ready(
                    functools.partial(self._is_entry_claimable, busy_projects=busy)
                )
                if entry is not None:
                    from asf.api.service.slot_control import record_drive_claimed

                    self._drive_active.add(entry.run_id)
                    record_drive_claimed(self, entry.run_id)
                    return entry.run_id
            if self._drive_stopped:
                return None
            self._drive_condition.wait()


def run_claimed_manual(service: Any, run_id: str, action: Callable[[], Any]) -> None:
    """Atomically take over a queued or idle run for manual execution."""
    with service._drive_condition:
        service._drive_condition.wait_for(lambda: run_id not in service._drive_active)
        from asf.api.service.slot_control import record_drive_claimed, record_drive_released

        was_queued = service._queue.remove(run_id)
        service._drive_active.add(run_id)
        record_drive_claimed(service, run_id)
    try:
        action()
    finally:
        service._invalidate_runs_cache()
        service._apply_requested_cancel(run_id)
        service._advance_split_chain(run_id)
        with service._drive_condition:
            service._drive_active.discard(run_id)
            record_drive_released(service, run_id)
            service._drive_condition.notify_all()
    if was_queued:
        service._drive_in_background(run_id)
