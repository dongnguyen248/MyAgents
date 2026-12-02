"""Tests for pre-flight hosting validation before run dispatch (Commit D / T010)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.service import FactoryService
from asf.integrations.hosting.actions import build_hosting_actions
from asf.integrations.hosting.ports import HostingError
from asf.integrations.hosting.provider_source import (
    PreflightError,
    ProviderLookup,
    build_preflight,
    provider_for_project,
)
from tests.unit.test_api_service import PROJECTS, FakeMetrics, build_engine

FAKE_TOKEN = "glpat-secret-preflight-token-999"


def test_build_preflight_noop_when_unconfigured_and_maps_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asf.integrations.hosting.provider_source as ps

    profiles: dict[str, dict[str, Any]] = {
        "no-host": {},
        "bad-cfg": {"repository": {"provider": "gitlab", "url": "https://gitlab.com/g/r"}},
        "git-proj": {
            "repository": {
                "provider": "gitlab",
                "url": "https://gitlab.com/g/r",
                "path": "/tmp/fake-repo",
            }
        },
    }
    preflight = build_preflight(profiles=lambda pid: profiles.get(pid), environ={})
    preflight("no-host")

    with pytest.raises(PreflightError) as cfg_err:
        preflight("bad-cfg")
    assert cfg_err.value.code == "HOSTING_CONFIG"

    seen_local: list[Path | None] = []

    class _FakeProvider:
        def verify_access(self, *, local_repo: Path | None = None) -> None:
            seen_local.append(local_repo)
            raise HostingError(f"403 denied ({FAKE_TOKEN})", status=403, retryable=False)

    monkeypatch.setattr(ps, "build_provider", lambda *a, **kw: _FakeProvider())
    with pytest.raises(PreflightError) as host_err:
        preflight("git-proj")
    assert host_err.value.code == "HOSTING_ERROR"
    assert FAKE_TOKEN not in str(host_err.value)
    assert seen_local == [Path("/tmp/fake-repo")]


def test_actions_and_preflight_build_identical_provider() -> None:
    profiles = {"p1": {"repository": {"provider": "gitlab", "url": "https://gitlab.com/org/app"}}}
    p_from_lookup = provider_for_project(
        "p1",
        ProviderLookup(profiles=lambda pid: profiles.get(pid), tokens=lambda pid: FAKE_TOKEN),
    )
    assert p_from_lookup is not None
    seen: list[Any] = []
    actions = build_hosting_actions(
        profiles=lambda pid: profiles.get(pid),
        clock=lambda: datetime(2026, 11, 30, tzinfo=UTC),
        tokens=lambda pid: FAKE_TOKEN,
        transport=lambda m, u, h, b: (seen.append(u), (200, {}))[1],
    )
    assert "run-pipeline" in actions
    assert getattr(p_from_lookup, "_raw_project_path", None) == "org/app"


def test_preflight_failure_fails_run_before_any_dispatch_and_redacts_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    engine = build_engine()
    dispatches = 0
    orig_dispatch = engine._dispatch

    def _spy_dispatch(run: Any) -> None:
        nonlocal dispatches
        dispatches += 1
        orig_dispatch(run)

    engine._dispatch = _spy_dispatch  # type: ignore[method-assign]

    def _failing_preflight(project_id: str) -> None:
        raise PreflightError("HOSTING_ERROR", f"Bad token {FAKE_TOKEN}")

    service = FactoryService(engine, projects=PROJECTS, metrics=FakeMetrics())
    service._preflight_override = _failing_preflight  # type: ignore[attr-defined]
    run = service.start_run("task-1", "proj-1", inputs={"spec": {"requirement": "Demo"}})
    service.wait_for_drives(timeout=2.0)

    assert run.state.stage == "FAILED"
    assert run.errors[0].code == "HOSTING_ERROR"
    assert FAKE_TOKEN not in run.errors[0].message
    assert dispatches == 0
    view = service.get_workflow(run.id)
    assert view is not None and view["status"] == "FAILED"
    assert FAKE_TOKEN not in str(view)
    assert FAKE_TOKEN not in caplog.text


def test_retry_run_resume_run_and_split_stop_on_preflight_failure() -> None:
    engine = build_engine()
    calls: list[str] = []
    should_fail = False

    def _preflight(project_id: str) -> None:
        calls.append(project_id)
        if should_fail:
            raise PreflightError("HOSTING_CONFIG", "Missing token")

    service = FactoryService(engine, projects=PROJECTS, metrics=FakeMetrics())
    service._preflight_override = _preflight  # type: ignore[attr-defined]
    run = service.start_run("task-1", "proj-1", inputs={"spec": {"requirement": "Demo"}})
    service.wait_for_drives(timeout=2.0)
    service.cancel_run(run.id)
    assert calls == ["proj-1"]

    should_fail = True
    retried = service.retry_run(run.id)
    assert retried is not None and retried["status"] == "FAILED"
    assert calls == ["proj-1", "proj-1"]

    failed_id = retried["id"]
    resumed = service.resume_run(failed_id)
    assert resumed is not None
    assert resumed["id"] != failed_id
    assert resumed["status"] == "FAILED"
    assert calls == ["proj-1", "proj-1", "proj-1"]
    assert engine.get(failed_id).state.stage == "FAILED"

    # Split part failing preflight stops the split chain (never advances queue)
    split_ctx = {
        "split": {
            "parentTaskId": "parent-1",
            "title": "Split",
            "index": 1,
            "total": 2,
            "batch": "b1",
            "queue": [{"taskId": "part-2", "title": "Part 2", "requirement": "Do part 2"}],
        }
    }
    p1 = service.start_run(
        "part-1", "proj-1", inputs={"spec": {"requirement": "Part 1"}}, context=split_ctx
    )
    assert p1.state.stage == "FAILED"
    service._advance_split_chain(p1.id)
    assert all(r.task_id != "part-2" for r in service._runs())
