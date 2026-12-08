"""A failing observer must warn once and never break the run."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from asf.common.observer_report import REPORT_EVERY, report_observer_failure, reset_observer_report
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.changeset_apply import apply_changeset
from asf.tools.changeset_observer import stop_diff_worker
from asf.tools.local_process import _NotificationQueue
from asf.tools.ports import FileObservation, MapFileCallback

CONTENT = "hello from the observer test\n"
LOG = logging.getLogger("asf.tools.changeset_observer")


@pytest.fixture(autouse=True)
def fresh_report() -> Iterator[None]:
    """Isolate the counters and drain the diff worker between tests.

    ``apply_changeset`` schedules a diff job on a background thread whose
    callback can log from that thread; draining it here keeps the "exactly one
    WARNING" assertions deterministic.
    """
    reset_observer_report()
    stop_diff_worker()
    yield
    stop_diff_worker()
    reset_observer_report()


def boom(_observation: FileObservation) -> None:
    raise RuntimeError("observer is down")


def fail() -> None:
    raise RuntimeError("observer is down")


def warnings_in(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def apply_with(observer: Callable[[FileObservation], None], root: Path) -> None:
    changes = ChangeSet(changes=[FileChange(path="a.txt", operation="create", content=CONTENT)])
    apply_changeset(root, changes, allow_relabel=False, on_file=observer)


def test_a_failing_map_observer_warns_once_and_the_apply_completes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)

    apply_with(MapFileCallback(boom), tmp_path)
    stop_diff_worker()

    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == CONTENT
    warnings = warnings_in(caplog)
    assert len(warnings) == 1
    assert "changeset.notify" in warnings[0]
    assert "RuntimeError" in warnings[0]
    assert "observer is down" not in warnings[0]


def test_the_same_failure_is_counted_not_logged_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)

    for attempt in range(3):
        root = tmp_path / f"run-{attempt}"
        root.mkdir()
        apply_with(MapFileCallback(boom), root)
        stop_diff_worker()
        assert (root / "a.txt").is_file()

    assert len(warnings_in(caplog)) == 1


def test_the_counter_reports_again_at_the_limit(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)

    for _ in range(REPORT_EVERY):
        report_observer_failure(LOG, site="unit.test", error=RuntimeError("x"))

    warnings = warnings_in(caplog)
    assert len(warnings) == 2
    assert f"occurrences={REPORT_EVERY}" in warnings[1]


def test_a_failing_queued_observer_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    notifications = _NotificationQueue()

    notifications.dispatch(fail)
    notifications.dispatch(fail)
    notifications._queue.join()

    warnings = warnings_in(caplog)
    assert len(warnings) == 1
    assert "command.worker" in warnings[0]
