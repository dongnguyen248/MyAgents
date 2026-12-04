"""Best-effort, metadata-only observation of file application."""

from __future__ import annotations

import difflib
import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Literal

from asf.tools.changeset import FileChange
from asf.tools.local_process import dispatch_command_notification
from asf.tools.ports import FileObservation, FileTiming, MapFileCallback

logger = logging.getLogger(__name__)
MAX_FILE_BYTES = 256_000
MAX_FILE_LINES = 5_000
MAX_CAPTURE_BYTES = 2_000_000
MAX_CAPTURE_FILES = 200
MAX_DIFF_JOBS = 32


@dataclass(frozen=True)
class FileApplication:
    path: str
    target: Path = field(repr=False)
    operation: Literal["create", "modify", "delete"]
    content: str | None = field(repr=False)


@dataclass(frozen=True)
class FileOutcome:
    error_code: str | None
    timing: FileTiming


@dataclass(frozen=True, repr=False)
class _DiffJob:
    application: FileApplication
    preimage: bytes
    callback: Callable[[FileObservation], None]


_jobs: queue.Queue[_DiffJob | None] = queue.Queue(MAX_DIFF_JOBS)
_worker_lock = threading.Lock()
_worker: threading.Thread | None = None


def _notify(callback: Callable[[FileObservation], None], observation: FileObservation) -> None:
    if isinstance(callback, MapFileCallback):
        try:
            callback(observation)
        except Exception:
            logger.debug("Map file observer failed", exc_info=False)
        return
    dispatch_command_notification(partial(callback, observation))


def _lines(value: bytes) -> list[str] | None:
    if len(value) > MAX_FILE_BYTES or b"\0" in value:
        return None
    try:
        lines = value.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None
    return lines if len(lines) <= MAX_FILE_LINES else None


def _diff_counts(job: _DiffJob) -> tuple[int, int] | None:
    content = job.application.content or ""
    if len(content) > MAX_FILE_BYTES:
        return None
    before = _lines(job.preimage)
    after = _lines(content.encode("utf-8"))
    if before is None or after is None:
        return None
    added = removed = 0
    for tag, old_start, old_end, new_start, new_end in difflib.SequenceMatcher(
        None, before, after, autojunk=True
    ).get_opcodes():
        if tag != "equal":
            removed += old_end - old_start
            added += new_end - new_start
    return added, removed


def _process_diffs() -> None:
    while True:
        job = _jobs.get()
        if job is None:
            _jobs.task_done()
            return
        try:
            counts = _diff_counts(job)
            if counts is not None:
                _publish_counts(job, counts)
        except Exception:
            logger.debug("Map file count unavailable", exc_info=False)
        finally:
            _jobs.task_done()
            del job


def _publish_counts(job: _DiffJob, counts: tuple[int, int]) -> None:
    application = job.application
    observation = FileObservation(
        application.path,
        application.operation,
        "moment",
        lines_added=counts[0],
        lines_removed=counts[1],
    )
    _notify(job.callback, observation)


def _schedule_diff(job: _DiffJob) -> None:
    global _worker
    try:
        if len(job.application.content or "") > MAX_FILE_BYTES:
            return
        with _worker_lock:
            if _worker is None or not _worker.is_alive():
                worker = threading.Thread(
                    target=_process_diffs, daemon=True, name="map-diff-worker"
                )
                worker.start()
                _worker = worker
        _jobs.put_nowait(job)
    except Exception:
        logger.debug("Map file count queue unavailable", exc_info=False)


def stop_diff_worker(timeout: float = 2.0) -> None:
    global _worker
    with _worker_lock:
        worker = _worker
        if worker is None or not worker.is_alive():
            _worker = None
            return
        try:
            queue.Queue.put_nowait(_jobs, None)
        except queue.Full:
            return
    worker.join(timeout=timeout)
    with _worker_lock:
        if not worker.is_alive():
            _worker = None


class ChangeObserver:
    def __init__(self, callback: Callable[[FileObservation], None]) -> None:
        self._callback = callback
        self._captured_bytes = 0
        self._captured_files = 0

    def start(self, application: FileApplication, at: datetime) -> bytes | None:
        _notify(
            self._callback,
            FileObservation(
                application.path, application.operation, "start", timing=FileTiming(at)
            ),
        )
        if application.operation == "create":
            return b""
        return self._capture(application.target)

    def end(
        self,
        application: FileApplication,
        preimage: bytes | None,
        outcome: FileOutcome,
    ) -> None:
        _notify(
            self._callback,
            FileObservation(
                application.path,
                application.operation,
                "end",
                error_code=outcome.error_code,
                timing=outcome.timing,
            ),
        )
        if outcome.error_code is None and preimage is not None:
            callback = self._moment_callback(application.path)
            if callback is not None:
                detached = FileApplication(
                    application.path,
                    Path(application.path),
                    application.operation,
                    application.content,
                )
                _schedule_diff(_DiffJob(detached, preimage, callback))

    def _moment_callback(self, path: str) -> Callable[[FileObservation], None] | None:
        factory = getattr(self._callback, "for_moment", None)
        if callable(factory):
            return factory(path)
        return self._callback

    def reject(self, change: FileChange, error_code: str) -> None:
        _notify(self._callback, FileObservation(change.path, change.operation, "start"))
        _notify(
            self._callback,
            FileObservation(change.path, change.operation, "end", error_code=error_code),
        )

    def _capture(self, target: Path) -> bytes | None:
        try:
            size = target.stat().st_size
            if (
                size > MAX_FILE_BYTES
                or self._captured_files >= MAX_CAPTURE_FILES
                or self._captured_bytes + size > MAX_CAPTURE_BYTES
            ):
                return None
            self._captured_files += 1
            self._captured_bytes += size
            with target.open("rb") as stream:
                data = stream.read(MAX_FILE_BYTES + 1)
            return data if len(data) <= size else None
        except OSError:
            logger.debug("Map file preimage unavailable", exc_info=False)
            return None
