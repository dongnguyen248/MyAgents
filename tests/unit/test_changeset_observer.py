from __future__ import annotations

from pathlib import Path
from queue import Full

import pytest

from asf.tools import changeset_observer
from asf.tools.changeset_observer import (
    MAX_CAPTURE_BYTES,
    MAX_CAPTURE_FILES,
    MAX_FILE_BYTES,
    MAX_FILE_LINES,
    ChangeObserver,
    FileApplication,
    _diff_counts,
    _DiffJob,
    _schedule_diff,
)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (b"binary\0data", "replacement"),
        (b"\xff", "replacement"),
        (b"a" * (MAX_FILE_BYTES + 1), "replacement"),
        (b"a\n" * (MAX_FILE_LINES + 1), "replacement"),
        (b"before", "a" * (MAX_FILE_BYTES + 1)),
        (b"before", "a\n" * (MAX_FILE_LINES + 1)),
    ],
)
def test_unavailable_counts_for_binary_or_oversized_files(before: bytes, after: str) -> None:
    application = FileApplication("file.py", Path("file.py"), "modify", after)
    job = _DiffJob(application, before, lambda observation: None)
    assert _diff_counts(job) is None


def test_count_boundaries_are_inclusive() -> None:
    content = "x\n" * MAX_FILE_LINES
    application = FileApplication("file.py", Path("file.py"), "create", content)
    job = _DiffJob(application, b"", lambda observation: None)
    assert _diff_counts(job) == (MAX_FILE_LINES, 0)


def test_preimage_capture_obeys_changeset_byte_budget(tmp_path: Path) -> None:
    observer = ChangeObserver(lambda observation: None)
    target = tmp_path / "source.py"
    target.write_bytes(b"a" * MAX_FILE_BYTES)
    for _ in range(MAX_CAPTURE_BYTES // MAX_FILE_BYTES):
        assert observer._capture(target) is not None
    target.write_bytes(b"a" * (MAX_CAPTURE_BYTES % MAX_FILE_BYTES + 1))
    assert observer._capture(target) is None


def test_preimage_capture_obeys_changeset_file_budget(tmp_path: Path) -> None:
    observer = ChangeObserver(lambda observation: None)
    target = tmp_path / "source.py"
    target.write_bytes(b"")
    for _ in range(MAX_CAPTURE_FILES):
        assert observer._capture(target) == b""
    assert observer._capture(target) is None


def test_full_diff_queue_drops_counts_without_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    observations: list[object] = []

    def reject(job: object) -> None:
        raise Full

    monkeypatch.setattr(changeset_observer._jobs, "put_nowait", reject)
    application = FileApplication("file.py", Path("file.py"), "create", "content")
    _schedule_diff(_DiffJob(application, b"", observations.append))
    assert observations == []


def test_stalled_diff_worker_does_not_retain_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gc
    import threading
    import weakref

    from asf.models import map_tap
    from asf.models.map_tap import set_default_map_tap
    from asf.tools.changeset import ChangeSet, FileChange
    from asf.tools.local import LocalSandbox
    from asf.tools.map_wrap import MapSandbox
    from asf.tools.ports import SandboxRunOptions

    entered = threading.Event()
    release = threading.Event()

    class StalledTap:
        def emit(self, event: object) -> None:
            if getattr(event, "metadata_update", None):
                entered.set()
                release.wait(timeout=5)

    class Workspace:
        def bound_run(self) -> str:
            return "run-weakref"

        def root(self) -> Path:
            return tmp_path

    workspace = Workspace()
    ref = weakref.ref(workspace)
    sandbox = MapSandbox(LocalSandbox(tmp_path), bound_run=workspace.bound_run)
    monkeypatch.setattr(map_tap, "_delivery_submit", lambda sink, event: sink.emit(event))
    set_default_map_tap(StalledTap())
    try:
        changes = ChangeSet(
            changes=[FileChange(path="new.py", operation="create", content="a\nb\n")]
        )
        sandbox.run_with_options((), changes, "HEAD", SandboxRunOptions())
        assert entered.wait(timeout=2)
        del sandbox, workspace
        gc.collect()
        assert ref() is None
    finally:
        release.set()
        changeset_observer._jobs.join()
        set_default_map_tap(None)


def test_diff_job_repr_omits_preimage_and_target(tmp_path: Path) -> None:
    application = FileApplication(
        "src/app.py", tmp_path / "secret-root" / "src" / "app.py", "modify", "SECRET_CONTENT"
    )
    job = _DiffJob(application, b"SECRET_PREIMAGE", lambda observation: None)
    assert "SECRET_CONTENT" not in repr(application)
    assert "secret-root" not in repr(application)
    assert "SECRET_PREIMAGE" not in repr(job)
