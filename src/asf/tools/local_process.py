"""Subprocess stream capture, tree termination, and POSIX rlimits for LocalSandbox."""

from __future__ import annotations

import contextlib
import contextvars
import logging
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from asf.agents._shared.security import redact_text
from asf.tools.ports import (
    CommandObservation,
    CommandResult,
    CommandSpec,
    MapCommandCallback,
    SandboxRunOptions,
)
from asf.tools.sandbox_python import scan_missing_modules_chunk

if TYPE_CHECKING:
    from asf.tools.local import SandboxResourceLimits

_TERMINATE_GRACE_SECONDS = 3.0
logger = logging.getLogger(__name__)
_MAX_COMMAND_NOTIFICATIONS = 1024


class _NotificationQueue:
    def __init__(self) -> None:
        self._queue: queue.Queue[Callable[[], None]] = queue.Queue(_MAX_COMMAND_NOTIFICATIONS)
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None

    def dispatch(self, callback: Callable[[], None]) -> None:
        try:
            with self._lock:
                if self._worker is None or not self._worker.is_alive():
                    worker = threading.Thread(target=self._process, daemon=True)
                    worker.start()
                    self._worker = worker
            context = contextvars.copy_context()
            self._queue.put_nowait(partial(context.run, callback))
        except Exception:
            logger.debug("Command notification unavailable", exc_info=False)

    def _process(self) -> None:
        while True:
            callback = self._queue.get()
            try:
                callback()
            except Exception:
                logger.debug("Command observer failed", exc_info=False)
            finally:
                self._queue.task_done()


_command_notifications = _NotificationQueue()
_observer_notifications = _NotificationQueue()


def dispatch_command_notification(callback: Callable[[], None]) -> None:
    _command_notifications.dispatch(callback)


def dispatch_observer_notification(callback: Callable[[], None]) -> None:
    _observer_notifications.dispatch(callback)


def _notify_command(options: SandboxRunOptions, observation: CommandObservation) -> None:
    if options.on_command is None:
        return
    if isinstance(options.on_command, MapCommandCallback):
        try:
            options.on_command(observation)
        except Exception:
            logger.debug("Map command observer failed", exc_info=False)
        return
    dispatch_command_notification(partial(options.on_command, observation))


def run_observed_command(
    operation: Callable[[], CommandResult], options: SandboxRunOptions, index: int
) -> CommandResult:
    _notify_command(options, CommandObservation(index, "start"))
    try:
        result = operation()
    except Exception as error:
        observation = CommandObservation(index, "end", error_code=type(error).__name__)
        _notify_command(options, observation)
        raise
    observation = CommandObservation(
        index, "end", result.exit_code, result.duration_ms, result.timed_out, result.skipped
    )
    _notify_command(options, observation)
    return result


class _CappedReader(threading.Thread):
    """Drains one pipe, keeping only the first ``limit`` bytes."""

    def __init__(self, stream: object, limit: int) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._limit = limit
        self.buffer = bytearray()
        self.truncated = False
        self.missing_modules: list[str] = []
        self.missing_truncated = False
        self._tail = ""

    def tail_text(self, max_chars: int = 200) -> str:
        with suppress(Exception):
            raw = bytes(self.buffer[-(max_chars * 4) :])
            return raw.decode("utf-8", errors="replace")[-max_chars:]
        return ""

    def run(self) -> None:
        try:
            while True:
                chunk = os.read(self._stream.fileno(), 65_536)  # type: ignore[attr-defined]
                if not chunk:
                    break
                self._handle_chunk(chunk)
        except OSError:
            pass
        finally:
            with suppress(Exception):
                self._stream.close()  # type: ignore[attr-defined]

    def _handle_chunk(self, chunk: bytes) -> None:
        self._tail, mod_trunc = scan_missing_modules_chunk(chunk, self._tail, self.missing_modules)
        self.missing_truncated = self.missing_truncated or mod_trunc
        room = self._limit - len(self.buffer)
        if room > 0:
            self.buffer += chunk[:room]
        if len(chunk) > max(room, 0):
            self.truncated = True


def _taskkill(pid: int, *, force: bool) -> None:
    args = ["taskkill", "/PID", str(pid), "/T"]
    if force:
        args.append("/F")
    with suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(args, capture_output=True, timeout=10, check=False)


def _terminate_windows_tree(process: subprocess.Popen) -> None:
    _taskkill(process.pid, force=False)
    try:
        process.wait(timeout=_TERMINATE_GRACE_SECONDS)
        return
    except subprocess.TimeoutExpired:
        pass
    _taskkill(process.pid, force=True)
    try:
        process.wait(timeout=_TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _terminate_tree(process: subprocess.Popen) -> None:
    """Stop a timed-out command and every process it spawned."""
    if sys.platform == "win32":
        _terminate_windows_tree(process)
        return
    try:
        pgid: int | None = os.getpgid(process.pid)
    except (ProcessLookupError, PermissionError):
        pgid = None
    if pgid is not None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGTERM)
    try:
        process.wait(timeout=_TERMINATE_GRACE_SECONDS)
        return
    except subprocess.TimeoutExpired:
        pass
    if pgid is not None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)
    try:
        process.wait(timeout=_TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _rlimit_preexec(limits: SandboxResourceLimits):  # noqa: ANN202
    """Build a preexec_fn applying the configured POSIX rlimits."""

    def apply() -> None:
        if sys.platform == "win32":
            return
        import resource

        if limits.cpu_seconds is not None:
            resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_seconds, limits.cpu_seconds))
        if limits.memory_bytes is not None:
            resource.setrlimit(resource.RLIMIT_AS, (limits.memory_bytes, limits.memory_bytes))
        if limits.max_processes is not None:
            resource.setrlimit(resource.RLIMIT_NPROC, (limits.max_processes, limits.max_processes))

    return apply


def skipped_command_result() -> CommandResult:
    """Build a synthetic CommandResult for a command skipped after failure or timeout."""
    return CommandResult(exit_code=-1, stdout="", stderr="", duration_ms=0, skipped=True)


def effective_step_timeout(spec: CommandSpec, deadline: float | None) -> float | None:
    """Return remaining timeout in seconds, or None when the step deadline has expired."""
    if deadline is None:
        return float(spec.timeout_seconds)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    return min(float(spec.timeout_seconds), remaining)


@dataclass(frozen=True)
class ProgressContext:
    """Optional heartbeat callback, interval, and cancel event for running commands."""

    callback: Callable[[dict[str, Any]], None] | None = None
    interval_seconds: float = 15.0
    cancel_event: threading.Event | None = None


ACTIVE_TEST_HOOKS: contextvars.ContextVar[ProgressContext | None] = contextvars.ContextVar(
    "asf_active_test_hooks", default=None
)
_CANCEL_LOCK = threading.Lock()
_CANCEL_SIGNALS: dict[str, threading.Event] = {}


def get_cancel_signal(run_id: str) -> threading.Event:
    """Return or create the per-run cancellation Event."""
    with _CANCEL_LOCK:
        event = _CANCEL_SIGNALS.get(run_id)
        if event is None:
            event = threading.Event()
            _CANCEL_SIGNALS[run_id] = event
        return event


def set_cancel_signal(run_id: str) -> None:
    """Signal any active test subprocess for run_id to terminate immediately."""
    with _CANCEL_LOCK:
        event = _CANCEL_SIGNALS.get(run_id)
        if event is None:
            event = threading.Event()
            _CANCEL_SIGNALS[run_id] = event
        event.set()


def clear_cancel_signal(run_id: str) -> None:
    """Remove the per-run cancellation Event once the step finishes."""
    with _CANCEL_LOCK:
        _CANCEL_SIGNALS.pop(run_id, None)


def build_command_progress(
    options: Any,
    hooks: ProgressContext | None,
    bounds: tuple[int, int, float],
) -> ProgressContext | None:
    """Merge SandboxRunOptions and ambient ACTIVE_TEST_HOOKS into a ProgressContext."""
    callback = options.on_progress or (hooks.callback if hooks else None)
    cancel_event = options.cancel_event or (hooks.cancel_event if hooks else None)
    if callback is None and cancel_event is None:
        return None
    interval = (
        hooks.interval_seconds
        if options.on_progress is None and hooks is not None
        else options.progress_interval_seconds
    )
    cmd_idx, cmd_total, timeout_sec = bounds
    if callback is None:
        return ProgressContext(interval_seconds=interval, cancel_event=cancel_event)

    def _wrapped(payload: dict[str, Any]) -> None:
        callback(
            {
                **payload,
                "commandIndex": cmd_idx,
                "commandTotal": cmd_total,
                "timeoutSeconds": int(timeout_sec),
            }
        )

    return ProgressContext(callback=_wrapped, interval_seconds=interval, cancel_event=cancel_event)


def wait_process_with_timeout(
    process: subprocess.Popen[bytes],
    readers: list[_CappedReader],
    timeout_seconds: float,
    progress: ProgressContext | None = None,
) -> bool:
    """Wait for process up to timeout_seconds, emitting heartbeats and killing on cancel/expiry."""
    timed_out = False
    started = time.monotonic()
    last_emit = started
    poll_step = min(0.2, progress.interval_seconds) if progress else 0.2
    while True:
        if progress and progress.cancel_event is not None and progress.cancel_event.is_set():
            _terminate_tree(process)
            break
        remaining = timeout_seconds - (time.monotonic() - started)
        if remaining <= 0:
            timed_out = True
            _terminate_tree(process)
            break
        if _poll_once(process, min(poll_step, remaining)):
            break
        last_emit = _maybe_emit_progress(readers, started, last_emit, progress)
    for reader in readers:
        reader.join(timeout=5)
    return timed_out


def _poll_once(process: subprocess.Popen[bytes], wait_sec: float) -> bool:
    try:
        process.wait(timeout=max(0.01, wait_sec))
        return True
    except subprocess.TimeoutExpired:
        return False


def _maybe_emit_progress(
    readers: list[_CappedReader],
    started: float,
    last_emit: float,
    progress: ProgressContext | None,
) -> float:
    if progress is None or progress.callback is None:
        return last_emit
    now = time.monotonic()
    if now - last_emit < progress.interval_seconds:
        return last_emit
    combined = "\n".join(r.tail_text(200) for r in readers if r.tail_text(200))
    tail = redact_text(combined)[-200:] if combined else ""
    progress.callback({"elapsedSeconds": int(now - started), "tail": tail})
    return now
