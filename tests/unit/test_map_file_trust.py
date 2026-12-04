from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

import pytest

from asf.tools.map_file_trust import MAX_TREE_FILES, MapFileLabels, RunFileTrust, _consume_paths
from asf.tools.map_label_policy import load_label_policy


def _wait_for_snapshot(index: RunFileTrust, run_id: str) -> frozenset[str] | None:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        snapshot = index.snapshot(run_id)
        if snapshot is not None:
            return snapshot
        time.sleep(0.01)
    return None


def test_snapshot_is_nonblocking_and_published_once(tmp_path: Path) -> None:
    entered = threading.Event()
    resume = threading.Event()
    calls: list[int] = []

    def loader(root: Path, cancelled: threading.Event) -> frozenset[str]:
        calls.append(1)
        entered.set()
        resume.wait(2)
        return frozenset({"src/main.py"})

    index = RunFileTrust(loader)
    index.start("run-1", lambda: tmp_path)
    assert entered.wait(1)
    assert index.snapshot("run-1") is None
    threads = [
        threading.Thread(target=index.start, args=("run-1", lambda: tmp_path)) for _ in range(5)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    resume.set()
    assert _wait_for_snapshot(index, "run-1") == frozenset({"src/main.py"})
    assert len(calls) == 1
    index.release("run-1")
    assert index.snapshot("run-1") is None


def test_failed_or_released_worker_never_publishes_paths(tmp_path: Path) -> None:
    entered = threading.Event()
    resume = threading.Event()

    def loader(root: Path, cancelled: threading.Event) -> frozenset[str]:
        entered.set()
        resume.wait(2)
        return frozenset({"src/main.py"})

    index = RunFileTrust(loader)
    index.start("run-1", lambda: tmp_path)
    assert entered.wait(1)
    index.release("run-1")
    resume.set()
    assert index.snapshot("run-1") is None

    def failed(root: Path, cancelled: threading.Event) -> frozenset[str]:
        raise RuntimeError("PRIVATE-NOTE-SYNTHETIC")

    index = RunFileTrust(failed)
    index.start("run-2", lambda: tmp_path)
    assert _wait_for_snapshot(index, "run-2") is None


def test_tree_limit_rejects_more_than_twenty_thousand_files() -> None:
    paths: set[str] = set()
    data = b"".join(f"file-{index}.py\0".encode() for index in range(MAX_TREE_FILES + 1))
    with pytest.raises(ValueError):
        _consume_paths(bytearray(data), paths)


def test_git_tree_ignores_untracked_files(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init")
    (tmp_path / "committed.py").write_text("value = 1\n", encoding="utf-8")
    git("add", "committed.py")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-m",
        "test: create fixture",
        "-m",
        "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
    )
    (tmp_path / "untracked.py").write_text("value = 2\n", encoding="utf-8")
    index = RunFileTrust()
    index.start("run-1", lambda: tmp_path)
    assert _wait_for_snapshot(index, "run-1") == frozenset({"committed.py"})
    index.release("run-1")


def test_git_timeout_leaves_tree_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow_git(root: Path) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(5)"], stdout=subprocess.PIPE
        )

    monkeypatch.setattr("asf.tools.map_file_trust.start_committed_tree_read", slow_git)
    monkeypatch.setattr("asf.tools.map_file_trust.TREE_TIMEOUT_SECONDS", 0.1)
    index = RunFileTrust()
    index.start("run-1", lambda: tmp_path)
    time.sleep(0.5)
    assert index.snapshot("run-1") is None
    index.release("run-1")


def test_root_lookup_timeout_never_publishes_late_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    resume = threading.Event()
    loader_called = threading.Event()

    def root() -> Path:
        entered.set()
        resume.wait(2)
        return tmp_path

    def loader(path: Path, cancelled: threading.Event) -> frozenset[str]:
        loader_called.set()
        return frozenset({"private.py"})

    monkeypatch.setattr("asf.tools.map_file_trust.TREE_TIMEOUT_SECONDS", 0.1)
    index = RunFileTrust(loader)
    index.start("run-1", root)
    assert entered.wait(1)
    time.sleep(0.2)
    resume.set()
    assert _wait_for_snapshot(index, "run-1") is None
    assert not loader_called.is_set()
    index.release("run-1")


def test_root_factory_never_blocks_the_caller(tmp_path: Path) -> None:
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def factory() -> Callable[[], Path]:
        entered.set()
        release.wait(5)
        return lambda: tmp_path

    labels = MapFileLabels(load_label_policy({}), RunFileTrust(), lambda: "run-1", factory)

    def start() -> None:
        labels.start()
        finished.set()

    thread = threading.Thread(target=start)
    thread.start()
    try:
        assert entered.wait(1)
        assert finished.wait(1)
    finally:
        release.set()
        thread.join(5)
        labels.trust.release("run-1")


def test_root_factory_receives_original_run_context(tmp_path: Path) -> None:
    project = ContextVar("test_project", default="")

    def factory() -> Callable[[], Path] | None:
        return (lambda: tmp_path) if project.get() == "project-1" else None

    index = RunFileTrust(lambda root, cancelled: frozenset({"main.py"}))
    labels = MapFileLabels(load_label_policy({}), index, lambda: "run-1", factory)
    token = project.set("project-1")
    try:
        labels.start()
    finally:
        project.reset(token)
    assert _wait_for_snapshot(index, "run-1") == frozenset({"main.py"})
    index.release("run-1")
