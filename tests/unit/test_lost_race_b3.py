"""Tests for B3: TEST_PROGRESS heartbeats vs lost_race, fail-closed hijack, and stalled view."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import count

import pytest

from asf.agents.base import AgentRuntime
from asf.contracts.models import AgentMetadata, Artifact
from asf.models.fake import ScriptedModelGateway
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.ports import ConcurrentModificationError
from asf.storage.memory import InMemoryStore
from asf.tools.local_process import ACTIVE_TEST_HOOKS
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.unit.test_agent_base import DummyAgent


def _test_def() -> WorkflowDefinition:
    return WorkflowDefinition(
        id="wf-b3",
        name="B3 Workflow",
        version="1",
        steps=[
            WorkflowStepDef(
                id="test",
                name="Test",
                type="AGENT",
                stage="TESTING",
                agent_type="test",
                requires_approval=False,
                produces=["TEST_REPORT"],
            )
        ],
    )


def test_test_progress_heartbeat_does_not_cause_lost_race() -> None:
    now = [datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)]
    store = InMemoryStore()
    ids = count(1)
    runtime = AgentRuntime(
        models=ScriptedModelGateway([]),
        clock=lambda: now[0],
        new_id=lambda: f"id-{next(ids)}",
    )

    def run_test(request):
        hooks = ACTIVE_TEST_HOOKS.get()
        assert hooks is not None
        now[0] += timedelta(seconds=10)
        hooks.callback(
            {
                "commandIndex": 1,
                "commandTotal": 1,
                "elapsedSeconds": 10,
                "timeoutSeconds": 300,
            }
        )
        art = Artifact(
            id=f"art-{next(ids)}",
            type="TEST_REPORT",
            name="test",
            version="1",
            content={"verdict": "PASS"},
            created_by="agent-test",
            created_at=now[0],
        )
        return {"summary": "ok", "verdict": "PASS"}, [art]

    reg = AgentRegistry()
    reg.register(
        DummyAgent(
            runtime,
            metadata=AgentMetadata(
                id="agent-test", name="test", type="test", version="1", status="IDLE"
            ),
            run_behavior=run_test,
        )
    )
    orch = Orchestrator(
        definition=_test_def(),
        registry=reg,
        store=store,
        clock=lambda: now[0],
        new_id=lambda: f"run-{next(ids)}",
    )
    run = orch.start(task_id="t-b3", project_id="p-1", inputs={})
    finished = orch.tick(run.id)
    assert finished.state.stage == "COMPLETED"
    assert any(o.event and o.event.event_type == "TEST_PROGRESS" for o in finished.observations)


def test_external_in_flight_hijack_still_raises_lost_race() -> None:
    now = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)
    store = InMemoryStore()
    ids = count(1)
    runtime = AgentRuntime(
        models=ScriptedModelGateway([]),
        clock=lambda: now,
        new_id=lambda: f"id-{next(ids)}",
    )

    def hijack_mid_dispatch(request):
        live = store.get_execution("run-1")
        live.in_flight = "someone-else"
        store.save_execution(live)
        art = Artifact(
            id="art-1",
            type="TEST_REPORT",
            name="test",
            version="1",
            content={"verdict": "PASS"},
            created_by="agent-test",
            created_at=now,
        )
        return {"summary": "ok", "verdict": "PASS"}, [art]

    reg = AgentRegistry()
    reg.register(
        DummyAgent(
            runtime,
            metadata=AgentMetadata(
                id="agent-test", name="test", type="test", version="1", status="IDLE"
            ),
            run_behavior=hijack_mid_dispatch,
        )
    )
    orch = Orchestrator(
        definition=_test_def(),
        registry=reg,
        store=store,
        clock=lambda: now,
        new_id=lambda: f"run-{next(ids)}",
    )
    run = orch.start(task_id="t-b3", project_id="p-1", inputs={})
    with pytest.raises(ConcurrentModificationError, match="changed hands"):
        orch.tick(run.id)


def test_stalled_waiting_surfaces_lost_race_reason_and_adopt_cancel() -> None:
    pytest.importorskip("fastapi")
    from asf.api.service.slot_control import waiting_running_or_stalled

    class _FakeQueue:
        def position_of(self, _run_id: str) -> None:
            return None

    class _FakeService:
        _queue = _FakeQueue()
        _driver_info = {"run-x": {"lastStopReason": "lost_race"}}

        def _is_stalled(self, _run, _status: str) -> bool:
            return True

    class _FakeRun:
        id = "run-x"
        in_flight = None

    waiting = waiting_running_or_stalled(
        _FakeService(),
        _FakeRun(),  # type: ignore[arg-type]
        "RUNNING",
        {"kind": "NONE", "since": "2026-12-03T10:00:00Z", "suggestedActions": []},
    )
    assert waiting["kind"] == "STALLED"
    assert waiting["lastStopReason"] == "lost_race"
    assert "lost_race" in waiting["reason"]
    assert waiting["suggestedActions"] == ["adopt", "cancel"]
