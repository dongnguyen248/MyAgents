from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.local import LocalSandbox, SandboxSettings
from asf.tools.ports import CommandSpec, SandboxRunOptions


def test_local_sandbox_emits_redacted_test_progress_heartbeat(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    secret = "ghp_" + "0" * 36
    script = (
        f"import time; print('running tok={secret}', flush=True); time.sleep(0.7)"
    )
    sandbox = LocalSandbox(
        tmp_path,
        settings=SandboxSettings(python_executable=sys.executable, python_source="explicit"),
    )
    res = sandbox.run_with_options(
        (CommandSpec(argv=("python", "-c", script), timeout_seconds=10),),
        ChangeSet(changes=[FileChange(path="a.txt", operation="create", content="x\n")]),
        "HEAD",
        SandboxRunOptions(
            on_progress=events.append,
            progress_interval_seconds=0.2,
        ),
    )
    assert res.commands[0].exit_code == 0
    assert len(events) >= 1
    first = events[0]
    assert first["commandIndex"] == 1
    assert first["commandTotal"] == 1
    assert first["timeoutSeconds"] == 10
    assert "0" * 36 not in first.get("tail", "")


def test_local_sandbox_cancel_event_kills_process_tree_under_10s(tmp_path: Path) -> None:
    cancel_event = threading.Event()
    timer = threading.Timer(0.25, cancel_event.set)
    timer.start()
    sandbox = LocalSandbox(
        tmp_path,
        settings=SandboxSettings(python_executable=sys.executable, python_source="explicit"),
    )
    started = time.monotonic()
    try:
        res = sandbox.run_with_options(
            (
                CommandSpec(
                    argv=("python", "-c", "import time; time.sleep(10)"), timeout_seconds=30
                ),
                CommandSpec(argv=("python", "-c", "print('after')"), timeout_seconds=10),
            ),
            ChangeSet(changes=[FileChange(path="b.txt", operation="create", content="y\n")]),
            "HEAD",
            SandboxRunOptions(cancel_event=cancel_event),
        )
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started
    assert elapsed < 8.0
    assert res.commands[1].skipped is True


def test_tick_run_does_not_block_when_background_drive_is_active() -> None:
    pytest.importorskip("fastapi")
    from asf.api.service.commands import CommandsMixin

    class _FakeService(CommandsMixin):
        def __init__(self) -> None:
            self._drive_lock = threading.Lock()
            self._drive_active = {"run-60s"}
            self._invalidated = False
            self._engine = self

        def _invalidate_runs_cache(self) -> None:
            self._invalidated = True

        def get(self, run_id: str) -> Any:
            _ = run_id
            return SimpleNamespace(state=SimpleNamespace(stage="TESTING"))

        def tick(self, run_id: str) -> None:
            raise AssertionError(f"must not call synchronous tick while driving {run_id}")

        def flush_observations(self, run_id: str) -> None:
            _ = run_id

        def get_workflow(self, run_id: str) -> dict[str, Any]:
            return {"id": run_id, "status": "RUNNING"}

    svc = _FakeService()
    started = time.monotonic()
    view = svc.tick_run("run-60s")
    assert time.monotonic() - started < 0.2
    assert view == {"id": "run-60s", "status": "RUNNING"}
