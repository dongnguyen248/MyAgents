"""Asynchronous, run-scoped snapshots of committed Git paths."""

from __future__ import annotations

import contextvars
import logging
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from asf.tools.map_label_policy import MapLabelPolicy
from asf.tools.worktree import start_committed_tree_read

logger = logging.getLogger(__name__)

MAX_TREE_FILES = 20_000
MAX_TREE_PATH_BYTES = 4096
MAX_TREE_RUNS = 128
TREE_TIMEOUT_SECONDS = 30.0
TREE_POLL_SECONDS = 0.1
TREE_READ_BYTES = 4096

TreeLoader = Callable[[Path, threading.Event], frozenset[str]]
RootProvider = Callable[[], Path | None]
RootProviderFactory = Callable[[], RootProvider | None]
RunProvider = Callable[[], str | None]


@dataclass
class _RunTree:
    cancelled: threading.Event = field(default_factory=threading.Event)
    paths: frozenset[str] | None = None


class RunFileTrust:
    def __init__(self, loader: TreeLoader | None = None) -> None:
        self._loader = loader or _git_tree
        self._runs: dict[str, _RunTree] = {}
        self._lock = threading.Lock()
        self._worker_slots = threading.BoundedSemaphore(MAX_TREE_RUNS)

    def start(self, run_id: str, root: RootProvider) -> None:
        with self._lock:
            if run_id in self._runs or len(self._runs) >= MAX_TREE_RUNS:
                return
            state = _RunTree()
            self._runs[run_id] = state
            if not self._worker_slots.acquire(blocking=False):
                logger.info("Map tree unavailable: worker limit reached")
                return
        worker = threading.Thread(target=self._load, args=(run_id, state, root), daemon=True)
        try:
            worker.start()
        except RuntimeError:
            self._worker_slots.release()
            logger.info("Map tree unavailable: 0 files, 0 ms")

    def snapshot(self, run_id: str) -> frozenset[str] | None:
        with self._lock:
            state = self._runs.get(run_id)
            return state.paths if state is not None else None

    def release(self, run_id: str) -> None:
        with self._lock:
            state = self._runs.pop(run_id, None)
            if state is not None:
                state.cancelled.set()

    def _load(self, run_id: str, state: _RunTree, root: RootProvider) -> None:
        started = time.monotonic()
        deadline = started + TREE_TIMEOUT_SECONDS
        timer = threading.Timer(TREE_TIMEOUT_SECONDS, state.cancelled.set)
        timer.daemon = True
        paths: frozenset[str] | None = None
        try:
            timer.start()
            directory = root()
            if (
                directory is not None
                and not state.cancelled.is_set()
                and time.monotonic() < deadline
            ):
                paths = self._loader(directory, state.cancelled)
        except Exception:
            logger.debug("Map tree worker failed", exc_info=False)
        finally:
            timer.cancel()
            self._worker_slots.release()
        with self._lock:
            if (
                self._runs.get(run_id) is state
                and not state.cancelled.is_set()
                and time.monotonic() < deadline
            ):
                state.paths = paths
        elapsed = int((time.monotonic() - started) * 1000)
        logger.info("Map tree: %d files, %d ms", len(paths) if paths is not None else 0, elapsed)


@dataclass(frozen=True)
class MapFileLabels:
    policy: MapLabelPolicy
    trust: RunFileTrust
    run: RunProvider
    root: RootProviderFactory

    def label(self, path: str) -> str:
        run_id = self.run()
        committed = self.trust.snapshot(run_id) if run_id else None
        return self.policy.file(path, committed)

    def start(self) -> None:
        run_id = self.run()
        if run_id:
            context = contextvars.copy_context()
            self.trust.start(run_id, lambda: context.run(self._resolve_root))

    def _resolve_root(self) -> Path | None:
        root = self.root()
        return root() if root is not None else None


def _watch_process(
    process: subprocess.Popen[bytes], cancelled: threading.Event, finished: threading.Event
) -> None:
    deadline = time.monotonic() + TREE_TIMEOUT_SECONDS
    while not finished.wait(TREE_POLL_SECONDS):
        if cancelled.is_set() or time.monotonic() >= deadline:
            try:
                process.kill()
            except OSError:
                logger.debug("Map tree process already exited", exc_info=False)
            return


def _git_tree(root: Path, cancelled: threading.Event) -> frozenset[str]:
    process = start_committed_tree_read(root)
    finished = threading.Event()
    watcher = threading.Thread(
        target=_watch_process, args=(process, cancelled, finished), daemon=True
    )
    watcher.start()
    try:
        paths = _read_paths(process)
        if process.wait() != 0 or cancelled.is_set():
            raise RuntimeError("Git tree unavailable")
        return paths
    finally:
        finished.set()
        if process.poll() is None:
            process.kill()
            process.wait()


def _read_paths(process: subprocess.Popen[bytes]) -> frozenset[str]:
    if process.stdout is None:
        raise RuntimeError("Git tree unavailable")
    pending = bytearray()
    paths: set[str] = set()
    while chunk := process.stdout.read(TREE_READ_BYTES):
        pending.extend(chunk)
        _consume_paths(pending, paths)
        if len(pending) > MAX_TREE_PATH_BYTES:
            raise ValueError("Git tree path exceeds limit")
    if pending:
        raise ValueError("Invalid Git tree output")
    return frozenset(paths)


def _consume_paths(pending: bytearray, paths: set[str]) -> None:
    while b"\0" in pending:
        end = pending.index(0)
        if end > MAX_TREE_PATH_BYTES:
            raise ValueError("Git tree path exceeds limit")
        paths.add(bytes(pending[:end]).decode("utf-8"))
        del pending[: end + 1]
        if len(paths) > MAX_TREE_FILES:
            raise ValueError("Git tree exceeds file limit")
