"""Subprocess stream capture, tree termination, and POSIX rlimits for LocalSandbox."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from typing import TYPE_CHECKING

from asf.tools.ports import CommandResult, CommandSpec
from asf.tools.sandbox_python import scan_missing_modules_chunk

if TYPE_CHECKING:
    from asf.tools.local import SandboxResourceLimits

_TERMINATE_GRACE_SECONDS = 3.0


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

    def run(self) -> None:
        try:
            while True:
                chunk = os.read(self._stream.fileno(), 65_536)  # type: ignore[attr-defined]
                if not chunk:
                    break
                self._tail, mod_trunc = scan_missing_modules_chunk(
                    chunk, self._tail, self.missing_modules
                )
                self.missing_truncated = self.missing_truncated or mod_trunc
                room = self._limit - len(self.buffer)
                if room > 0:
                    self.buffer += chunk[:room]
                if len(chunk) > max(room, 0):
                    self.truncated = True
        except OSError:
            pass
        finally:
            with suppress(Exception):
                self._stream.close()  # type: ignore[attr-defined]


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


def wait_process_with_timeout(
    process: subprocess.Popen[bytes],
    readers: list[_CappedReader],
    timeout_seconds: float,
) -> bool:
    """Wait for process up to timeout_seconds, terminating tree on expiry; return timed_out."""
    timed_out = False
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        _terminate_tree(process)
    for reader in readers:
        reader.join(timeout=5)
    return timed_out
