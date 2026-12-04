from __future__ import annotations

import asyncio
import gc
import json
import sys
import threading
import time
import unittest
import weakref
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from asf.api.map_routes import _stream, register_map_routes
from asf.api.service.map_hub import MapHub, set_active_map_hub
from asf.api.service.map_publisher import MapPublisher, install_live_map
from asf.contracts.map_events import MapEvent
from asf.contracts.models import ActivityEvent
from asf.models.map_tap import emit_safely, set_default_map_tap
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.local import LocalRepository, LocalSandbox
from asf.tools.map_wrap import MapRepository, MapSandbox, MapTransport
from asf.tools.ports import CommandSpec, SandboxError
from tests.unit.map_delivery_helpers import wait_for_map_delivery
from tests.unit.test_map_tap import run_agent
from tests.unit.test_map_wrap import FakeTransport

TS = datetime(2026, 11, 23, 9, 0, 0, tzinfo=UTC)


class BlockingMapHub(MapHub):
    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def emit(self, event: MapEvent) -> None:
        if not self.entered.is_set():
            self.entered.set()
            self.release.wait(timeout=5)
        super().emit(event)


class BoundWorkspace:
    def run_id(self) -> str:
        return "run-collection"


def test_stalled_delivery_does_not_retain_repository_workspace(tmp_path: Path) -> None:
    hub = BlockingMapHub()
    workspace = BoundWorkspace()
    reference = weakref.ref(workspace)
    set_default_map_tap(hub)
    try:
        (tmp_path / "input.py").write_text("ok", encoding="utf-8")
        repo = MapRepository(LocalRepository(tmp_path), bound_run=workspace.run_id)
        assert repo.read_file("input.py", "HEAD") == "ok"
        assert hub.entered.wait(timeout=2)
        del repo, workspace
        gc.collect()
        assert reference() is None
    finally:
        hub.release.set()
        wait_for_map_delivery()
        set_default_map_tap(None)


def wait_until_paused() -> dict[str, Any]:
    client = TestClient(register_map_routes(FastAPI(), StubService()))
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        payload = client.get("/map/snapshot", params={"runId": "run-1"}).json()
        if payload["telemetryPaused"]:
            return payload
        time.sleep(0.01)
    raise AssertionError("map delivery did not pause")


def test_stalled_hub_does_not_block_real_ports_and_exposes_drops(tmp_path: Path) -> None:
    before_workers = {id(t) for t in threading.enumerate() if t.name == "map-delivery"}
    hub = BlockingMapHub()
    set_default_map_tap(hub)
    set_active_map_hub(hub)
    try:
        (tmp_path / "input.py").write_text("ok", encoding="utf-8")
        repo = MapRepository(LocalRepository(tmp_path), bound_run=lambda: "run-1")
        assert repo.read_file("input.py", "HEAD") == "ok"
        assert hub.entered.wait(timeout=2)
        start = time.monotonic()
        sandbox = MapSandbox(LocalSandbox(tmp_path), bound_run=lambda: "run-1")
        changes = ChangeSet(changes=[FileChange(path="new.py", operation="create", content="x")])
        assert sandbox.run((CommandSpec((sys.executable, "-c", "pass")),), changes, "HEAD")
        assert time.monotonic() - start < 1
        before = wait_until_paused()["droppedEvents"]
        emit_safely(hub, make_event("run-1", 500))
        payload = wait_until_paused()
        assert payload["droppedEvents"] == before + 1
        assert (
            len(
                [
                    t
                    for t in threading.enumerate()
                    if t.name == "map-delivery" and id(t) not in before_workers
                ]
            )
            == 1
        )
    finally:
        hub.release.set()
        wait_for_map_delivery()
        set_default_map_tap(None)
        set_active_map_hub(None)


def test_stalled_hub_prioritizes_ends_and_errors_over_progress(tmp_path: Path) -> None:
    hub = BlockingMapHub()
    set_default_map_tap(hub)
    try:
        (tmp_path / "input.py").write_text("ok", encoding="utf-8")
        repo = MapRepository(LocalRepository(tmp_path), bound_run=lambda: "run-priority")
        with patch("asf.common.map_buffer.MAX_PENDING_EVENTS_PER_RUN", 2):
            assert repo.read_file("input.py", "HEAD") == "ok"
            assert hub.entered.wait(timeout=2)
            progress = make_event("run-priority", 1).model_copy(update={"progress": 10})
            error = make_event("run-priority", 2).model_copy(update={"status": "error"})
            emit_safely(hub, progress)
            emit_safely(hub, error)
            hub.release.set()
            wait_for_map_delivery()
        events, _ = hub.snapshot("run-priority")
        assert any(event.phase == "end" for event in events)
        assert any(event.id == error.id for event in events)
        assert all(event.id != progress.id for event in events)
    finally:
        hub.release.set()
        wait_for_map_delivery()
        set_default_map_tap(None)


def test_distinct_hubs_with_same_run_id_receive_independent_events() -> None:
    first = MapHub()
    second = MapHub()
    emit_safely(first, make_event("shared-run", 1))
    emit_safely(second, make_event("shared-run", 2))
    wait_for_map_delivery()
    assert [event.id for event in first.snapshot("shared-run")[0]] == ["evt-1"]
    assert [event.id for event in second.snapshot("shared-run")[0]] == ["evt-2"]


def test_live_map_install_injects_worker_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("asf.models.map_tap._delivery_submit", None)
    budget = SimpleNamespace(
        max_prompt_tokens=None, max_completion_tokens=None, max_model_calls=None
    )
    hub = install_live_map(budget)
    try:
        emit_safely(hub, make_event("installed-run", 1))
        wait_for_map_delivery()
        assert [event.id for event in hub.snapshot("installed-run")[0]] == ["evt-1"]
    finally:
        set_default_map_tap(None)
        set_active_map_hub(None)


def test_unconfigured_delivery_does_not_call_tap_directly(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("asf.models.map_tap._delivery_submit", None)
    monkeypatch.setattr("asf.models.map_tap._delivery_warning_shown", False)
    hub = MapHub()
    emit_safely(hub, make_event("unconfigured-run", 1))
    emit_safely(hub, make_event("unconfigured-run", 2))
    assert hub.snapshot("unconfigured-run")[0] == []
    assert caplog.text.count("delivery is not configured") == 1


def test_queued_late_end_survives_terminal_run_cleanup() -> None:
    hub = BlockingMapHub()
    start = make_event("late-run", 1).model_copy(update={"phase": "start", "status": "running"})
    terminal = make_event("late-run", 2).model_copy(update={"type": "run", "status": "ok"})
    end = start.model_copy(update={"id": "real-end", "phase": "end", "status": "ok"})
    try:
        emit_safely(hub, start)
        assert hub.entered.wait(timeout=2)
        emit_safely(hub, terminal)
        emit_safely(hub, end)
        hub.release.set()
        wait_for_map_delivery()
        events, _ = hub.snapshot("late-run")
        assert [event.id for event in events] == ["evt-1", "evt-2", "real-end"]
        assert all(not event.outcome_unknown for event in events)
    finally:
        hub.release.set()
        wait_for_map_delivery()


def test_real_map_ports_deliver_to_http_snapshot(tmp_path: Path) -> None:
    hub = MapHub()
    set_default_map_tap(hub)
    set_active_map_hub(hub)
    try:
        (tmp_path / "input.py").write_text("value = 1\n", encoding="utf-8")
        repo = MapRepository(LocalRepository(tmp_path), bound_run=lambda: "run-1")
        sandbox = MapSandbox(LocalSandbox(tmp_path), bound_run=lambda: "run-1")
        assert repo.read_file("input.py", "HEAD").splitlines() == ["value = 1"]
        changes = ChangeSet(changes=[FileChange(path="new.py", operation="create", content="x\n")])
        result = sandbox.run(
            (CommandSpec((sys.executable, "-c", "print('private-output')")),), changes, "HEAD"
        )
        assert result.commands[0].exit_code == 0
        wait_for_map_delivery()
        client = TestClient(register_map_routes(FastAPI(), StubService()))
        response = client.get("/map/snapshot", params={"runId": "run-1"})
        assert response.status_code == 200
        events = response.json()["events"]
        assert [
            (event["action"], event["phase"]) for event in events if event["phase"] != "moment"
        ] == [
            ("read", "start"),
            ("read", "end"),
            ("create", "start"),
            ("create", "end"),
            ("run", "start"),
            ("run", "end"),
        ]
        assert "private-output" not in response.text
        assert len({event["spanId"] for event in events if event["phase"] == "start"}) == 3
    finally:
        set_default_map_tap(None)
        set_active_map_hub(None)


def test_map_transport_delivers_through_worker_to_snapshot() -> None:
    hub = MapHub()
    set_default_map_tap(hub)
    set_active_map_hub(hub)
    try:
        transport = MapTransport(FakeTransport(), bound_run=lambda: "run-1")
        transport("GET", "https://private-host.invalid/private-path", {}, None)
        wait_for_map_delivery()
        client = TestClient(register_map_routes(FastAPI(), StubService()))
        response = client.get("/map/snapshot", params={"runId": "run-1"})
        events = response.json()["events"]
        assert [(event["action"], event["phase"]) for event in events] == [
            ("fetch", "start"),
            ("fetch", "end"),
        ]
        assert "private-host" not in response.text
        assert "private-path" not in response.text
    finally:
        set_default_map_tap(None)
        set_active_map_hub(None)


def test_unknown_command_never_reaches_snapshot_details_or_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    private = "private-command-identifier"
    hub = MapHub()
    set_default_map_tap(hub)
    set_active_map_hub(hub)
    try:
        sandbox = MapSandbox(LocalSandbox(tmp_path), bound_run=lambda: "run-1")
        with pytest.raises(SandboxError) as caught:
            changes = ChangeSet(
                changes=[FileChange(path="new.py", operation="create", content="x")]
            )
            sandbox.run((CommandSpec((private,)),), changes, "HEAD")
        wait_for_map_delivery()
        client = TestClient(register_map_routes(FastAPI(), StubService()))
        response = client.get("/map/snapshot", params={"runId": "run-1"})
        assert private not in str(caught.value)
        assert private not in str(caught.value.details)
        assert private not in caplog.text
        assert private not in response.text
        assert any(event["action"] == "run" for event in response.json()["events"])
    finally:
        set_default_map_tap(None)
        set_active_map_hub(None)


@pytest.mark.parametrize(("event_type", "action"), [("agent", None), ("model", "think")])
def test_agent_and_model_emitters_deliver_through_worker_to_snapshot(
    event_type: str, action: str | None
) -> None:
    hub = MapHub()
    set_active_map_hub(hub)
    try:
        assert run_agent(hub).status == "SUCCESS"
        wait_for_map_delivery()
        client = TestClient(register_map_routes(FastAPI(), StubService()))
        response = client.get("/map/snapshot", params={"runId": "run-1"})
        events = [event for event in response.json()["events"] if event["type"] == event_type]
        assert [(event["phase"], event.get("action")) for event in events] == [
            ("start", action),
            ("end", action),
        ]
        assert "write it" not in response.text
        assert "a spec draft" not in response.text
    finally:
        set_default_map_tap(None)
        set_active_map_hub(None)


def make_event(run_id: str, number: int) -> MapEvent:
    return MapEvent(
        id=f"evt-{number}",
        ts=TS,
        run_id=run_id,
        span_id=f"span-{number}",
        type="agent",
        station="agents",
        phase="moment",
        status="ok",
        label="spec",
        agent_id="agent-spec",
    )


class StubResult:
    def __init__(self, output: Any) -> None:
        self.output = output


class StubRun:
    def __init__(self, run_id: str, results: list[StubResult]) -> None:
        self.id = run_id
        self.results = results
        self.project_id = "project-1"


class StubService:
    def __init__(
        self, runs: list[StubRun] | None = None, profiles: dict[str, Any] | None = None
    ) -> None:
        self._stored = runs or []
        self._project_profiles = profiles or {}

    def get_workflow(self, run_id: str) -> dict[str, Any] | None:
        if run_id == "run-1":
            return {"status": "RUNNING"}
        return None

    def _runs(self) -> list[StubRun]:
        return list(self._stored)


class StubRequest:
    """A request that reports a disconnect after a set poll count."""

    def __init__(self, disconnect_after: int) -> None:
        self._disconnect_after = disconnect_after
        self.checks = 0

    async def is_disconnected(self) -> bool:
        self.checks += 1
        return self.checks > self._disconnect_after


class MapRoutesTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_active_map_hub(None)

    def test_routes_absent_without_an_active_hub(self) -> None:
        set_active_map_hub(None)
        app = register_map_routes(FastAPI(), StubService())
        client = TestClient(app, raise_server_exceptions=False)
        self.assertEqual(client.get("/map/snapshot", params={"runId": "run-1"}).status_code, 404)

    def test_snapshot_carries_events_budget_and_counters(self) -> None:
        hub = MapHub()
        hub.emit(make_event("run-1", 1))
        set_active_map_hub(hub)
        app = register_map_routes(FastAPI(), StubService())
        client = TestClient(app)
        response = client.get("/map/snapshot", params={"runId": "run-1"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "RUNNING")
        self.assertEqual(len(payload["events"]), 1)
        self.assertEqual(payload["counters"]["stations"], {"agents": 1})
        self.assertEqual(payload["counters"]["agents"], {"agent-spec": 1})
        self.assertIn("budget", payload)

    def test_operator_message_is_absent_from_events_snapshot_and_stream(self) -> None:
        secret = "PRIVATE-NOTE-SYNTHETIC"
        hub = MapHub()
        publisher = MapPublisher(None, hub)
        event = ActivityEvent(
            id="operator-event",
            timestamp=TS,
            project_id="project-1",
            event_type="WORKFLOW_FAILED",
            message=f"Failed by operator: {secret}",
            metadata={"runId": "run-1"},
        )
        publisher.publish(event)
        wait_for_map_delivery()
        events, _ = hub.snapshot("run-1")
        self.assertNotIn(secret, json.dumps([item.to_contract() for item in events]))
        set_active_map_hub(hub)
        client = TestClient(register_map_routes(FastAPI(), StubService()))
        snapshot = client.get("/map/snapshot", params={"runId": "run-1"})
        self.assertNotIn(secret, snapshot.text)

        async def first_chunk() -> str:
            stream = _stream(StubService(), hub, "run-1", StubRequest(0))
            return await anext(stream)

        self.assertNotIn(secret, asyncio.run(first_chunk()))

    def test_blocked_run_releases_tree_without_exposing_reason(self) -> None:
        hub = MapHub()
        event = ActivityEvent(
            id="blocked-event",
            timestamp=TS,
            project_id="project-1",
            event_type="WORKFLOW_BLOCKED",
            message="PRIVATE-BLOCK-REASON",
            metadata={"runId": "run-1"},
        )
        with patch("asf.api.service.map_publisher._file_trust.release") as release:
            MapPublisher(None, hub).publish(event)
        wait_for_map_delivery()
        release.assert_called_once_with("run-1")
        events, _ = hub.snapshot("run-1")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].status, "blocked")
        self.assertNotIn("PRIVATE-BLOCK-REASON", json.dumps(events[0].to_contract()))

    def test_terminal_cleanup_survives_map_emit_failure(self) -> None:
        hub = MapHub()
        event = ActivityEvent(
            id="blocked-event",
            timestamp=TS,
            project_id="project-1",
            event_type="WORKFLOW_BLOCKED",
            message="blocked",
            metadata={"runId": "run-1"},
        )
        with (
            patch.object(hub, "emit", side_effect=RuntimeError),
            patch("asf.api.service.map_publisher._file_trust.release") as release,
        ):
            MapPublisher(None, hub).publish(event)
        release.assert_called_once_with("run-1")

    def snapshot_payload(self, service: StubService) -> dict[str, Any]:
        hub = MapHub()
        hub.emit(make_event("run-1", 1))
        set_active_map_hub(hub)
        app = register_map_routes(FastAPI(), service)
        client = TestClient(app)
        response = client.get("/map/snapshot", params={"runId": "run-1"})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_snapshot_exposes_the_change_request_link(self) -> None:
        run = StubRun(
            "run-1",
            [
                StubResult({"hosting": "skipped"}),
                StubResult(
                    {
                        "changeRequest": {
                            "id": "42",
                            "url": "https://git.example.com/g/p/-/merge_requests/42",
                            "state": "opened",
                        },
                        "pipeline": {"status": "success"},
                    }
                ),
            ],
        )
        profiles = {
            "project-1": {
                "repository": {"provider": "gitlab", "url": "https://git.example.com/g/p"}
            }
        }
        payload = self.snapshot_payload(StubService([run], profiles))
        self.assertEqual(
            payload["hosting"],
            {"url": "https://git.example.com/g/p/-/merge_requests/42", "number": "42"},
        )

    def test_snapshot_strips_userinfo_query_and_fragment_from_the_url(self) -> None:
        dirty = (
            "https://oauth2:tok-userinfo-1@git.example.com:8443/g/p/-/merge_requests/42"
            "?access_token=tok-query-2#tok-fragment-3"
        )
        run = StubRun("run-1", [StubResult({"changeRequest": {"id": "42", "url": dirty}})])
        profiles = {
            "project-1": {
                "repository": {"provider": "gitlab", "url": "https://git.example.com:8443/g/p"}
            }
        }
        payload = self.snapshot_payload(StubService([run], profiles))
        self.assertEqual(
            payload["hosting"],
            {"url": "https://git.example.com:8443/g/p/-/merge_requests/42", "number": "42"},
        )
        blob = json.dumps(payload)
        for secret in ("tok-userinfo-1", "tok-query-2", "tok-fragment-3", "oauth2"):
            self.assertNotIn(secret, blob)

    def test_snapshot_hides_hosting_without_metadata_or_with_a_bad_url(self) -> None:
        self.assertIsNone(self.snapshot_payload(StubService())["hosting"])
        odd = StubRun("run-1", [StubResult({"changeRequest": {"id": "7", "url": "ftp://x/7"}})])
        self.assertIsNone(self.snapshot_payload(StubService([odd]))["hosting"])
        no_id = StubRun("run-1", [StubResult({"changeRequest": {"url": "https://x/7"}})])
        self.assertIsNone(self.snapshot_payload(StubService([no_id]))["hosting"])

    def test_snapshot_uses_only_trusted_repository_and_numeric_id(self) -> None:
        profiles = {
            "project-1": {
                "repository": {"provider": "github", "url": "https://github.com/owner/project.git"}
            }
        }
        dirty_url = "https://other.example/PRIVATE-URL-SECRET"
        run = StubRun("run-1", [StubResult({"changeRequest": {"id": "42", "url": dirty_url}})])
        payload = self.snapshot_payload(StubService([run], profiles))
        self.assertEqual(
            payload["hosting"], {"url": "https://github.com/owner/project/pull/42", "number": "42"}
        )
        self.assertNotIn("PRIVATE-URL-SECRET", json.dumps(payload))
        run.results = [StubResult({"changeRequest": {"id": "not-a-number", "url": dirty_url}})]
        self.assertIsNone(self.snapshot_payload(StubService([run], profiles))["hosting"])

    def test_snapshot_unknown_run_is_404(self) -> None:
        set_active_map_hub(MapHub())
        app = register_map_routes(FastAPI(), StubService())
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/map/snapshot", params={"runId": "ghost"})
        self.assertEqual(response.status_code, 404)

    def test_stream_ends_when_the_client_disconnects(self) -> None:
        hub = MapHub()
        hub.emit(make_event("run-1", 1))
        request = StubRequest(disconnect_after=2)

        async def collect() -> list[str]:
            lines: list[str] = []
            async for chunk in _stream(StubService(), hub, "run-1", request):
                lines.append(chunk)
            return lines

        lines = asyncio.run(asyncio.wait_for(collect(), timeout=5))
        self.assertEqual(len(lines), 1)
        self.assertIn('"evt-1"', lines[0])
        self.assertGreaterEqual(request.checks, 3)


if __name__ == "__main__":
    unittest.main()


class MapTrackedTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_active_map_hub(None)

    def _client(self, hub: MapHub) -> TestClient:
        set_active_map_hub(hub)
        app = register_map_routes(FastAPI(), StubService())
        return TestClient(app, raise_server_exceptions=False)

    def test_tracked_true_when_the_hub_has_the_run(self) -> None:
        hub = MapHub()
        hub.emit(make_event("run-1", 1))
        response = self._client(hub).get("/map/snapshot", params={"runId": "run-1"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["tracked"])
        self.assertEqual(len(payload["events"]), 1)

    def test_tracked_false_when_only_the_service_knows_the_run(self) -> None:
        response = self._client(MapHub()).get("/map/snapshot", params={"runId": "run-1"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["tracked"])
        self.assertEqual(payload["status"], "RUNNING")
        self.assertEqual(payload["events"], [])
        self.assertEqual(payload["counters"], {"stations": {}, "agents": {}, "errors": {}})

    def test_404_when_neither_the_hub_nor_the_service_knows_the_run(self) -> None:
        response = self._client(MapHub()).get("/map/snapshot", params={"runId": "ghost"})
        self.assertEqual(response.status_code, 404)

    def test_rejected_run_reports_untracked_capacity_reason(self) -> None:
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"ASF_LIVE_MAP_MAX_RUNS": "1"}):
            hub = MapHub()
            hub.emit(make_event("run-active", 1))
            hub.emit(make_event("run-1", 1))
            response = self._client(hub).get("/map/snapshot", params={"runId": "run-1"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["tracked"])
        self.assertFalse(payload["partial"])
        self.assertEqual(payload["reason"], "capacity")

    def test_demo_app_http_snapshot_reports_capacity_rejection_for_registered_run(
        self,
    ) -> None:
        import os
        from tempfile import TemporaryDirectory
        from unittest import mock

        from asf.api.app import create_app
        from asf.api.demo import build_demo
        from asf.api.service.map_hub import active_map_hub

        with (
            TemporaryDirectory() as directory,
            mock.patch.dict(os.environ, {"ASF_LIVE_MAP": "1", "ASF_LIVE_MAP_MAX_RUNS": "1"}),
        ):
            service, _engine, _store = build_demo(Path(directory), ephemeral=True)
            service._drive_in_background = lambda _run_id: None
            hub = active_map_hub()
            assert hub is not None
            hub.emit(make_event("active-run", 1))
            run = service.start_run("cap-task", "vhpc", inputs={"spec": {"requirement": "x"}})
            hub.emit(make_event(run.id, 1))
            app = register_map_routes(create_app(service), service)
            client = TestClient(app, raise_server_exceptions=False)
            response = client.get("/map/snapshot", params={"runId": run.id})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["tracked"])
        self.assertEqual(payload["reason"], "capacity")


def test_repair_loop_sanitizes_secret_paths_across_logs_map_and_http(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from asf.agents.base import AgentRuntime
    from asf.agents.fix.agent import FixAgent, FixPrompts, FixSettings
    from asf.contracts.models import ModelRequest, ModelResponse, ModelUsage
    from asf.models import ModelGateway
    from asf.models.map_tap import MapTapGateway, map_call_context
    from asf.tools.fake import InMemoryRepository
    from tests.unit.test_fix_agent import fix_request_with

    class RecordingGateway(ModelGateway):
        def __init__(self, replies: list[str]) -> None:
            self._replies = list(replies)
            self.requests: list[ModelRequest] = []

        def complete(self, request: ModelRequest) -> ModelResponse:
            self.requests.append(request)
            text = self._replies.pop(0)
            return ModelResponse(
                content=text,
                model=request.model or "fake-1",
                usage=ModelUsage(prompt_tokens=1, completion_tokens=1),
                finish_reason="stop",
            )

    hub = MapHub()
    set_default_map_tap(hub)
    set_active_map_hub(hub)
    gateway = RecordingGateway(
        [
            "DELETE: C:\\Users\\alice\\secret-proj\\src\\x.py\n",
            "FILE: src/missing.py\n<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE\n",
        ]
    )
    runtime = AgentRuntime(MapTapGateway(gateway, hub), lambda: TS, lambda: "fix-id-1")
    repo = InMemoryRepository({"main": {"src/app.py": "x = 1\n"}})
    agent = FixAgent(
        runtime,
        repo,
        FixSettings(prompts=FixPrompts("Fix it"), edit_format="blocks", repair_attempts=1),
    )
    base_request = fix_request_with(
        [{"path": "src/app.py", "operation": "modify", "content": "x = 2\n"}],
        ["src/app.py"],
    )
    request = base_request.model_copy(update={"metadata": {"runId": "run-leak"}})
    with (
        caplog.at_level(logging.DEBUG),
        map_call_context(request, TS),
    ):
        result = agent.execute(request)
    wait_for_map_delivery()
    assert result.status == "FAILED"
    assert len(gateway.requests) == 2
    repair_prompt = gateway.requests[1].messages[-1].content
    assert "C:\\Users\\alice" not in repair_prompt
    assert "secret-proj" not in repair_prompt
    assert "src/missing.py" in result.errors[0].message or "file (.py)" in result.errors[0].message

    app = register_map_routes(FastAPI(), StubService())
    snapshot_json = json.dumps(
        TestClient(app, raise_server_exceptions=False)
        .get("/map/snapshot", params={"runId": "run-leak"})
        .json()
    )
    events_json = json.dumps([e.to_contract() for e in hub.snapshot("run-leak")[0]])
    errors_json = json.dumps([e.model_dump(mode="json") for e in result.errors])
    for leak in ("alice", "secret-proj", "C:\\Users"):
        assert leak not in caplog.text
        assert leak not in snapshot_json
        assert leak not in events_json
        assert leak not in errors_json
