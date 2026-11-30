"""FactoryService driver — the background drive, pool and retry scheduler.

``DriverMixin`` carries these methods of ``FactoryService`` (a pure
split of the former single service.py; no behavior change).
The facade in the package ``__init__`` combines the mixins.
Attribute and cross-group method declarations below describe
the state the facade's ``__init__`` establishes and the
sibling parts provide — declarations only, never assignments.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from asf.api.scheduler import RunScheduler
from asf.api.service import (
    _TERMINAL_STAGES,
    logger,
)
from asf.api.service.queue import LANE_NEW, LANE_RESUME, RunQueue
from asf.api.service.review_state import is_human_wait
from asf.orchestrator.engine import Orchestrator
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.ports import ConcurrentModificationError
from asf.workflow.definition import WorkflowStepDef

# Drive-specific log channel: why drives stop is the first thing an
# operator needs when a run stalls, so it gets its own logger name.
drive_logger = logging.getLogger("asf.api.drive")


def _drive_stop_reason(status: str) -> str:
    """The DRIVE_STOPPED reason for a status a drive cannot advance."""
    if status == "WAITING_APPROVAL":
        return "awaiting_approval"
    return {"ESCALATED": "escalated", "WAITING_RETRY": "retry_wait"}.get(status, "terminal")


def _adoptable(
    run: WorkflowExecution,
    drive_active: set[str],
    step: WorkflowStepDef | None,
    status: str,
) -> bool:
    """True when nobody owns this run and a drive should resume it.

    Terminal, in-flight, retry-scheduled and already-driving runs
    are owned elsewhere; a human gate is owned by its reviewers —
    but an AI review stage is owned by the review loop, so adoption
    resumes it like any running step.
    """
    if run.state.stage in ("COMPLETED", "FAILED", "CANCELLED"):
        return False
    if run.in_flight is not None or run.retry_at is not None:
        return False
    if run.id in drive_active:
        return False
    if is_human_wait(run, step):
        return False
    return status in ("RUNNING", "AI_REVIEWING")


class DriverMixin:
    # ------------------------------------------------------------------
    # run control
    # ------------------------------------------------------------------
    # Ceiling on automatic step executions per drive. A full workflow
    # needs ~11 ticks plus bounded fix rounds — far below this; the cap
    # only guards against a pathological no-progress loop.
    _DRIVE_LIMIT = 100

    # Drives run on a bounded pool of background worker threads: a
    # step can sit in a model call for minutes, and driving on the
    # request thread froze the whole API — the dashboard could not
    # even load its lists until the call returned. The pool bound
    # (execution.maxConcurrentRuns) also bounds how many runs can be
    # inside model calls at once. The stores keep one connection per
    # thread, so request threads and drive threads never share a
    # connection object. Workers are daemon threads; shutdown()
    # stops them cleanly.
    _on_run_terminal: Callable[[str, str, str], None] | None
    _engine: Orchestrator
    _clock: Callable[[], datetime] | None
    _scheduler: RunScheduler
    _max_concurrent_runs: int
    _drive_condition: threading.Condition
    _drive_active: set[str]
    _queue: RunQueue
    _drive_workers: list[threading.Thread]
    _drive_stopped: bool
    _driver_info: dict[str, dict[str, Any]]
    _adopt_attempts: dict[str, int]
    _adopt_seen: dict[str, tuple[str, int]]
    _stall_seconds: float
    _advance_split_chain: Callable[[str], None]
    _apply_requested_cancel: Callable[[str], bool]
    _invalidate_runs_cache: Callable[[], None]
    _runs: Callable[[], list[WorkflowExecution]]
    _workflow_status: Callable[[WorkflowExecution], str]
    _step_for_stage: Callable[[WorkflowExecution, str], WorkflowStepDef | None]
    _task_title: Callable[[WorkflowExecution], str]
    get_workflow: Callable[[str], dict[str, Any] | None]

    def _drive_in_background(
        self,
        run_id: str,
        *,
        lane: str | None = None,
        reason: str = "capacity",
        note: str | None = None,
    ) -> None:
        """Admits a run for driving (coalesced per run, ordered by the queue).

        Beyond the pool's capacity the run waits in the admission queue
        instead of piling up threads — see ``api/service/queue.py``.
        A run that is already being driven is left alone; a run that is
        already waiting keeps its position but may move to the resume
        lane, which is how a decided approval or a cleared escalation
        gets ahead of fresh backlog.
        """
        with self._drive_condition:
            if self._drive_stopped or run_id in self._drive_active:
                return
            run = self._run_quietly(run_id)
            self._queue.push(
                run_id,
                task_id=str(getattr(run, "task_id", "") or ""),
                project_id=str(getattr(run, "project_id", "") or ""),
                lane=lane or self._lane_for(run),
                reason=reason,
                agent_type=self._next_agent_type(run),
                note=note,
            )
            self._ensure_drive_workers_locked()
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

    def _ensure_drive_workers_locked(self) -> None:
        while len(self._drive_workers) < self._max_concurrent_runs:
            worker = threading.Thread(
                target=self._drive_pool_loop,
                name=f"asf-drive-pool-{len(self._drive_workers)}",
                daemon=True,
            )
            self._drive_workers.append(worker)
            # Start under the lock, like the old per-run threads, so
            # no waiter can observe a worker that has not started.
            worker.start()

    def _drive_pool_loop(self) -> None:
        while True:
            with self._drive_condition:
                run_id = self._claim_locked()
                if run_id is None:
                    return  # stopped
            try:
                self._drive_worker(run_id)
            except Exception:
                # _drive_worker is expected to contain drive errors;
                # a worker must never die and shrink the pool silently.
                logger.exception(
                    "Drive worker failed unexpectedly for run %s",
                    run_id,
                )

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
                entry = self._queue.pop_ready()
                if entry is not None:
                    self._drive_active.add(entry.run_id)
                    return entry.run_id
            if self._drive_stopped:
                return None
            self._drive_condition.wait()

    def _drive_worker(self, run_id: str) -> None:
        try:
            self._drive(run_id)
        finally:
            self._invalidate_runs_cache()
            with self._drive_condition:
                self._drive_active.discard(run_id)
                self._drive_condition.notify_all()
            # A cancel requested just as the drive parked (e.g. the run
            # reached an approval gate in the same moment) must not be
            # lost with the drive: nobody is dispatching now, so the
            # cancellation can be applied directly.
            self._apply_requested_cancel(run_id)
            # If this run was a split part that just completed, its
            # completion is what starts the next part.
            self._advance_split_chain(run_id)

    def _adopt_orphans(self) -> None:
        """Re-drive runs that should be moving but nobody is driving.

        A run can be orphaned by a backend restart between drives, a
        lost wake-up, or a drive that died with its thread. Adoption
        is deliberately narrow — status RUNNING or AI_REVIEWING,
        no step in flight, no scheduled retry (the retry scheduler
        owns those), no human approval/escalation, and no drive
        already active — and bounded: a run that makes no progress
        is adopted at most _ADOPT_LIMIT times in a row, then left
        alone (the workflow view reports it STALLED) with the
        give-up recorded on the run.
        """
        for run in self._runs():
            run_id = run.id
            progress = (run.state.stage, len(run.results))
            if self._adopt_seen.get(run_id) != progress:
                self._adopt_seen[run_id] = progress
                self._adopt_attempts[run_id] = 0
            step = self._step_for_stage(run, run.state.stage)
            status = self._workflow_status(run)
            if not _adoptable(run, self._drive_active, step, status):
                continue
            attempts = self._adopt_attempts.get(run_id, 0)
            if attempts >= self._ADOPT_LIMIT:
                if attempts == self._ADOPT_LIMIT:
                    self._adopt_attempts[run_id] = attempts + 1
                    self._note_drive_stop(run_id, "stalled")
                continue
            self._adopt_attempts[run_id] = attempts + 1
            drive_logger.info(
                "Adopting orphaned run %s (attempt %d/%d)",
                run_id,
                attempts + 1,
                self._ADOPT_LIMIT,
            )
            self._drive_in_background(run_id)

    def _wait_for_drive(self, run_id: str, timeout: float | None = None) -> None:
        """Wait until no drive is executing ``run_id``.

        A run still waiting in the admission queue is not executing, so
        this returns at once: a manual tick then takes the run over (see
        ``tick_run``), which is what an operator asking for a tick means.
        """
        with self._drive_condition:
            self._drive_condition.wait_for(
                lambda: run_id not in self._drive_active,
                timeout=timeout,
            )

    def wait_for_drives(self, timeout: float | None = None) -> None:
        """Block until every queued/running drive finishes."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._drive_condition:
            while self._drive_active or self._queue:
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                if remaining is not None and remaining <= 0:
                    return
                self._drive_condition.wait(timeout=remaining)

    # ------------------------------------------------------------------
    # admission queue (what is waiting, and why)
    # ------------------------------------------------------------------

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
        if not self._queue.contains(run_id):
            return False
        position = self._queue.position_of(run_id)
        if position is None:
            return False
        if position > 1:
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
        runs = {run.id: run for run in self._runs()}
        with self._drive_condition:
            active_ids = list(self._drive_active)
        return {
            "capacity": self._max_concurrent_runs,
            "active": [self._active_entry(run_id, runs.get(run_id)) for run_id in active_ids],
            "queued": self._queue.snapshot(),
            "queuedCount": len(self._queue),
        }

    def _active_entry(self, run_id: str, run: WorkflowExecution | None) -> dict[str, Any]:
        return {
            "runId": run_id,
            "taskId": "" if run is None else run.task_id,
            "projectId": "" if run is None else run.project_id,
            "title": "" if run is None else self._task_title(run),
            "agentType": self._next_agent_type(run),
        }

    def shutdown(self) -> None:
        """Stops the retry scheduler and the drive pool (clean exit)."""
        self.stop_scheduler()
        with self._drive_condition:
            self._drive_stopped = True
            self._drive_condition.notify_all()
            workers = list(self._drive_workers)
        for worker in workers:
            worker.join(timeout=5)

    def _flush_observations_quietly(self, run_id: str) -> None:
        # RuntimeError: nothing to deliver to. ValueError: another
        # thread is dispatching this run right now and the engine will
        # not flush mid-dispatch. At-least-once delivery; a later
        # flush retries.
        with suppress(RuntimeError, ValueError):
            self._engine.flush_observations(run_id)

    # Consecutive orphan adoptions per run before the drive gives
    # up and leaves the run to be reported STALLED.
    _ADOPT_LIMIT = 3

    def _note_drive_stop(
        self,
        run_id: str,
        reason: str,
        *,
        error_type: str | None = None,
        record: bool = True,
    ) -> None:
        """Bookkeep a drive stop and (usually) record it on the run.

        The DRIVE_STOPPED event puts the reason in the run's own
        history — an operator reading the run later can see why it
        stopped moving — while ``_driver_info`` feeds the workflow
        view's live driver summary. Recording is best-effort: the
        run may be mid-dispatch by another writer.
        """
        info = self._driver_info.setdefault(run_id, {})
        info["lastStopReason"] = reason
        if error_type is not None:
            info["lastErrorType"] = error_type
        if not record:
            return
        with suppress(Exception):
            self._engine.record_event(
                run_id,
                "DRIVE_STOPPED",
                f"Drive stopped: {reason}",
                metadata={
                    "reason": reason,
                    **({"errorType": error_type} if error_type else {}),
                },
            )
        self._flush_observations_quietly(run_id)

    def _drive(self, run_id: str) -> None:
        """Advance a run automatically until it needs a human or stops.

        Ticks while the run is RUNNING and each tick makes progress, so a
        run flows on its own from one approval gate to the next — and
        through the code/test/fix steps in between — without anyone
        pressing a "next step" button. Stops at approval gates
        (WAITING_APPROVAL), terminal stages, scheduled retries (the tick
        makes no progress until the backoff is due) and escalations.
        Best-effort by design: a dispatch problem (e.g. an interrupted
        run awaiting recover()) stops the drive and leaves the run for
        manual handling instead of failing the request that triggered it.

        Every exit is classified and recorded on the run as a
        DRIVE_STOPPED event (see _note_drive_stop) — a drive never
        just silently stops anymore.
        """
        ticks = 0
        stop_reason: str | None = None
        stop_error: str | None = None
        for _ in range(self._DRIVE_LIMIT):
            if self._apply_requested_cancel(run_id):
                stop_reason = "cancelled"
                break
            run = self._engine.get(run_id)
            status = self._workflow_status(run)
            # A retry-waiting run whose deadline has arrived is
            # drivable again — that wake-up is the retry scheduler's
            # whole job. Before the deadline, ticking is pointless
            # (the engine would no-op) and the drive stops.
            retry_due = (
                status == "WAITING_RETRY"
                and run.retry_at is not None
                and self._scheduler_clock() >= run.retry_at
            )
            if status not in ("RUNNING", "AI_REVIEWING") and not retry_due:
                stop_reason = _drive_stop_reason(status)
                break
            before = (run.state.stage, len(run.results))
            try:
                self._engine.tick(run_id)
                ticks += 1
                info = self._driver_info.setdefault(run_id, {})
                if self._clock is not None:
                    info["lastTickAt"] = self._clock().isoformat()
            except ConcurrentModificationError:
                # Another writer owns this run now (a racing drive, a
                # manual tick, a second process). Losing the claim is
                # a normal outcome, not a run failure: stop this drive
                # and let the owner (or a later drive) carry the run.
                drive_logger.warning(
                    "Drive for run %s stopped: the run was claimed by another writer",
                    run_id,
                )
                stop_reason = "lost_race"
                break
            except Exception as error:
                drive_logger.exception(
                    "Drive for run %s stopped on an unexpected error",
                    run_id,
                )
                stop_reason = "error"
                stop_error = type(error).__name__
                break
            if self._apply_requested_cancel(run_id):
                stop_reason = "cancelled"
                break
            # Publish the step's events (its STEP_STARTED line and the
            # agent's result events) now, not only when the whole drive
            # parks: SSE subscribers see the run's log grow step by step.
            self._flush_observations_quietly(run_id)
            after = self._engine.get(run_id)
            if (after.state.stage, len(after.results)) == before:
                stop_reason = "no_progress"
                break
        else:
            stop_reason = "no_progress"
        # A drive that never got to tick because the run was already
        # parked/terminal adds no information to the run's history;
        # error, lost-race and cancel stops are always recorded.
        record = ticks > 0 or stop_reason in ("error", "lost_race", "cancelled")
        if stop_reason is not None:
            self._note_drive_stop(run_id, stop_reason, error_type=stop_error, record=record)
        # ValueError: another thread is dispatching this run right
        # now (a manual tick racing the drive) and the engine will
        # not flush mid-dispatch. At-least-once delivery; retried on
        # a later flush.
        with suppress(RuntimeError, ValueError):
            self._engine.flush_observations(run_id)
        self._sync_retry_schedule(run_id)
        self._notify_run_terminal(run_id)

    def _notify_run_terminal(self, run_id: str) -> None:
        """Fires the assembly's terminal hook when the run is finished.

        Idempotent on the receiver's side: drives can observe the
        same terminal run more than once (e.g. a startup re-drive of
        an already finished run), and the hook must tolerate that.
        """
        if self._on_run_terminal is None:
            return
        try:
            run = self._engine.get(run_id)
        except Exception:
            return
        if run.state.stage not in _TERMINAL_STAGES:
            return
        try:
            self._on_run_terminal(run.id, run.project_id, run.state.stage)
        except Exception:
            logger.exception(
                "Terminal hook failed for run %s (stage %s)",
                run_id,
                run.state.stage,
            )

    def _scheduler_clock(self) -> datetime:
        """Clock for the retry scheduler: the service's injected
        clock, else the engine's, else (stub assemblies only) UTC now."""
        clock = self._clock or getattr(self._engine, "_clock", None)
        if clock is not None:
            return clock()
        return datetime.now(UTC)

    def _sync_retry_schedule(self, run_id: str) -> None:
        """Registers a parked run's retry_at with the scheduler.

        Called when a drive parks: if the run is waiting out a retry
        backoff, the scheduler will drive it again when the backoff
        expires — no manual tick needed. A run without a pending
        retry is unregistered (its schedule, if any, is stale).
        """
        try:
            run = self._engine.get(run_id)
        except Exception:
            return
        if run.retry_at is not None:
            self._scheduler.register(run_id, run.retry_at)
        else:
            self._scheduler.unregister(run_id)

    def stop_scheduler(self) -> None:
        """Stops the retry scheduler thread (tests/shutdown)."""
        self._scheduler.stop()

    def drive_run(self, run_id: str) -> dict[str, Any] | None:
        """Auto-advance a run to its next stopping point; returns its view."""
        self._wait_for_drive(run_id)
        self._drive(run_id)
        return self.get_workflow(run_id)

    def drive_active_runs(self) -> None:
        """Auto-advance every known mid-flight run (used at API startup).

        A run left at a work stage by a backend restart continues to its
        next approval gate on its own. A run left with ``in_flight`` set
        had its dispatch interrupted by the stop — at startup nothing
        can still be in flight, so the stale marker is recovered
        (the interrupted step replays) instead of stranding the run.
        """
        for run in self._runs():
            if run.in_flight is not None:
                try:
                    self._engine.recover(
                        run.id,
                        reason="API startup: the previous backend stopped mid-dispatch",
                        retry_interrupted=True,
                    )
                except Exception:
                    continue
                run = self._engine.get(run.id)
            if run.retry_at is not None:
                # Parked on a retry backoff when the backend stopped:
                # the scheduler drives it when the backoff expires
                # (a retry_at already in the past fires at once).
                self._scheduler.register(run.id, run.retry_at)
            if self._workflow_status(run) in ("RUNNING", "AI_REVIEWING"):
                self._drive_in_background(run.id)
        # A split part that completed just before the previous backend
        # stopped may never have started its successor; the chain
        # state lives in the completed run's context, so re-checking
        # every completed split part here restarts any stalled chain.
        for run in self._runs():
            if run.state.stage == "COMPLETED":
                self._advance_split_chain(run.id)
