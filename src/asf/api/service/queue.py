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

import itertools
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime

__all__ = ["LANE_NEW", "LANE_RESUME", "QueueEntry", "RunQueue"]

LANE_NEW = "new"
LANE_RESUME = "resume"

_LANE_RANK = {LANE_RESUME: 0, LANE_NEW: 1}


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
    #: Re-queue attempts while it waited (diagnostics only).
    pushed_again: int = 0

    @property
    def sort_key(self) -> tuple[int, int]:
        return (_LANE_RANK.get(self.lane, len(_LANE_RANK)), self.sequence)

    def to_contract(self, position: int, now: datetime | None = None) -> dict:
        """Dashboard shape: identity, lane, position and how long it waited."""
        waited = (now - self.enqueued_at).total_seconds() if now is not None else None
        return {
            "runId": self.run_id,
            "taskId": self.task_id,
            "projectId": self.project_id,
            "lane": self.lane,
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

    # -- writes -------------------------------------------------------

    def push(
        self,
        run_id: str,
        *,
        task_id: str = "",
        project_id: str = "",
        lane: str = LANE_NEW,
        reason: str = "capacity",
        agent_type: str | None = None,
        note: str | None = None,
    ) -> QueueEntry:
        """Queues ``run_id``, or refreshes the entry it already has.

        Refreshing never moves the run: the original sequence and
        enqueue time win, and a lane can only improve (new -> resume).
        """
        with self._lock:
            now = self._now()
            existing = self._entries.get(run_id)
            if existing is not None:
                entry = replace(
                    existing,
                    lane=_better_lane(existing.lane, lane),
                    reason=reason,
                    agent_type=agent_type or existing.agent_type,
                    note=note or existing.note,
                    task_id=task_id or existing.task_id,
                    project_id=project_id or existing.project_id,
                    pushed_again=existing.pushed_again + 1,
                )
            else:
                entry = QueueEntry(
                    run_id=run_id,
                    task_id=task_id,
                    project_id=project_id,
                    lane=lane,
                    reason=reason,
                    agent_type=agent_type,
                    note=note,
                    enqueued_at=now,
                    sequence=next(self._sequence),
                )
            self._entries[run_id] = entry
            return entry

    def remove(self, run_id: str) -> bool:
        with self._lock:
            return self._entries.pop(run_id, None) is not None

    def pop_ready(self, ready: Callable[[QueueEntry], bool] | None = None) -> QueueEntry | None:
        """Removes and returns the first entry ``ready`` accepts (lane order)."""
        with self._lock:
            for entry in self._ordered():
                if ready is not None and not ready(entry):
                    continue
                del self._entries[entry.run_id]
                return entry
            return None

    # -- reads --------------------------------------------------------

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

    # -- internals ----------------------------------------------------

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
