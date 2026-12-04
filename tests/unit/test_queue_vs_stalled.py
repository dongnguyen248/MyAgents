"""Tests for QUEUED vs STALLED, slot diagnostics, test-pool offload, and adopt."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from asf.agents.base import AgentRuntime
from asf.api.app import create_app
from asf.api.service import FactoryService
from asf.approval.models import ApprovalPolicy
from asf.approval.service import ApprovalService
from asf.contracts.models import AgentMetadata, Artifact, RunMetrics
from asf.models.fake import ScriptedModelGateway
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.storage.memory import InMemoryApprovalRepository
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.unit.test_agent_base import DummyAgent

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
_METRICS = RunMetrics(durationSeconds=0.0, revisionCount=0, attempt=1)


def _two_step_definition() -> WorkflowDefinition:
    return WorkflowDefinition(
        id="wf-q",
        name="Queue WF",
        version="1",
        steps=[
            WorkflowStepDef(
                id="implement",
                name="Implement",
                type="AGENT",
                stage="IMPLEMENTING",
                agent_type="implement",
                requires_approval=False,
                produces=["CODE"],
            ),
            WorkflowStepDef(
                id="test",
                name="Test",
                type="AGENT",
                stage="TESTING",
                agent_type="test",
                requires_approval=False,
                consumes=["CODE"],
                produces=["TEST_REPORT"],
            ),
        ],
    )


def _build_service(
    *,
    impl_fn: Any = None,
    test_fn: Any = None,
    now_fn: Any = None,
    max_concurrent: int = 2,
    slot_warn_seconds: float = 1800,
) -> tuple[FactoryService, Orchestrator]:
    clock = now_fn or (lambda: NOW)
    ids = iter(f"id-{i}" for i in range(1, 200))
    rt = AgentRuntime(
        models=ScriptedModelGateway([]),
        clock=clock,
        new_id=lambda: next(ids),
    )
    reg = AgentRegistry()

    def _default_impl(req: Any) -> tuple[dict[str, Any], list[Artifact]]:
        if impl_fn is not None:
            impl_fn(req)
        return (
            {"summary": "ok"},
            [
                Artifact(
                    id=next(ids),
                    type="CODE",
                    name="code",
                    version="1",
                    content={"text": "ok"},
                    created_by="agent-implement",
                    created_at=clock(),
                )
            ],
        )

    def _default_test(req: Any) -> tuple[dict[str, Any], list[Artifact]]:
        if test_fn is not None:
            test_fn(req)
        return (
            {"summary": "pass", "verdict": "PASS"},
            [
                Artifact(
                    id=next(ids),
                    type="TEST_REPORT",
                    name="report",
                    version="1",
                    content={"report": {"verdict": "PASS"}},
                    created_by="agent-test",
                    created_at=clock(),
                )
            ],
        )

    reg.register(
        DummyAgent(
            rt,
            metadata=AgentMetadata(
                id="agent-implement", name="impl", type="implement", version="1", status="IDLE"
            ),
            run_behavior=_default_impl,
        )
    )
    reg.register(
        DummyAgent(
            rt,
            metadata=AgentMetadata(
                id="agent-test", name="test", type="test", version="1", status="IDLE"
            ),
            run_behavior=_default_test,
        )
    )
    orch = Orchestrator(
        _two_step_definition(),
        reg,
        clock=clock,
        new_id=lambda: next(ids),
        approvals=ApprovalService(InMemoryApprovalRepository(), id_factory=lambda: next(ids)),
        approval_policy=ApprovalPolicy(reviewers=["rev"]),
    )
    svc = FactoryService(
        orch,
        projects={"p1": {"id": "p1", "name": "P1", "workflow": "wf-q"}},
        clock=clock,
        max_concurrent_runs=max_concurrent,
    )
    svc._slot_warn_seconds = slot_warn_seconds  # type: ignore[attr-defined]
    return svc, orch


def test_queued_run_is_never_stalled_and_runs_when_slot_frees() -> None:
    gate = threading.Event()
    entered = threading.Event()
    entered_count = 0
    lock = threading.Lock()
    current_time = [NOW]

    def _blocking_impl(req: Any) -> None:
        nonlocal entered_count
        if req.task_id in ("t1", "t2"):
            with lock:
                entered_count += 1
                if entered_count >= 2:
                    entered.set()
            gate.wait(timeout=5)

    svc, _ = _build_service(
        impl_fn=_blocking_impl,
        now_fn=lambda: current_time[0],
        max_concurrent=2,
        slot_warn_seconds=30,
    )
    try:
        r1 = svc.start_run("t1", "p1")
        r2 = svc.start_run("t2", "p1")
        assert entered.wait(timeout=5)
        r3 = svc.start_run("t3", "p1")
        r4 = svc.start_run("t4", "p1")

        # Advance clock past 60s stall threshold AND past 30s slot_warn_seconds
        current_time[0] = NOW + timedelta(seconds=90)

        v3 = svc.get_workflow(r3.id)
        v4 = svc.get_workflow(r4.id)
        assert v3 is not None and v4 is not None
        assert v3["status"] == "QUEUED"
        assert v3["waiting"]["kind"] == "QUEUED"
        assert "position 1" in v3["waiting"]["reason"]
        assert "Running:" in v3["waiting"]["reason"]
        assert v3["waiting"]["suggestedActions"] == ["cancel"]
        assert v4["waiting"]["suggestedActions"] == ["cancel", "prioritize"]

        # Slot diagnostics endpoint + prioritize endpoint
        client = TestClient(create_app(svc))
        diag = client.get("/diagnostics/slots")
        assert diag.status_code == 200
        payload = diag.json()
        assert len(payload["active"]) == 2
        assert payload["active"][0]["longHeld"] is True
        assert payload["warnings"]

        prio = client.post(f"/runs/{r4.id}/queue/prioritize")
        assert prio.status_code == 200
        assert prio.json()["queued"][0]["runId"] == r4.id

        # Free slots -> r3 and r4 complete
        gate.set()
        svc.wait_for_drives(timeout=10)
        assert svc.get_workflow(r3.id)["status"] == "COMPLETED"  # type: ignore[index]
        assert svc.get_workflow(r4.id)["status"] == "COMPLETED"  # type: ignore[index]
        assert svc.get_workflow(r1.id)["status"] == "COMPLETED"  # type: ignore[index]
        assert svc.get_workflow(r2.id)["status"] == "COMPLETED"  # type: ignore[index]
    finally:
        gate.set()
        svc.shutdown()


def test_real_orphan_reports_stalled_and_adopt_completes_it() -> None:
    current_time = [NOW]
    svc, orch = _build_service(now_fn=lambda: current_time[0], max_concurrent=2)
    try:
        # Create an orphan directly on orchestrator (never queued, never driven)
        run = orch.start(project_id="p1", task_id="t-orphan")
        svc.track(run.id)
        current_time[0] = NOW + timedelta(seconds=120)

        view = svc.get_workflow(run.id)
        assert view is not None
        assert view["waiting"]["kind"] == "STALLED"
        assert view["waiting"]["suggestedActions"] == ["adopt", "cancel"]

        # Adopt via POST /runs/{id}/drive
        client = TestClient(create_app(svc))
        res = client.post(f"/runs/{run.id}/drive")
        assert res.status_code == 200
        svc.wait_for_drives(timeout=10)
        assert svc.get_workflow(run.id)["status"] == "COMPLETED"  # type: ignore[index]
    finally:
        svc.shutdown()


def test_long_running_test_steps_do_not_starve_other_runs() -> None:
    test_gate = threading.Event()
    tests_entered = threading.Event()
    count = 0
    lock = threading.Lock()

    def _slow_test(req: Any) -> None:
        nonlocal count
        if req.task_id in ("t1", "t2"):
            with lock:
                count += 1
                if count >= 2:
                    tests_entered.set()
            test_gate.wait(timeout=5)

    svc, orch = _build_service(test_fn=_slow_test, max_concurrent=2)
    try:
        svc.start_run("t1", "p1")
        svc.start_run("t2", "p1")
        assert tests_entered.wait(timeout=5)

        # Both t1 & t2 are in TESTING; t3 still gets a drive slot & finishes IMPLEMENTING.
        r3 = svc.start_run("t3", "p1")
        deadline = threading.Event()
        for _ in range(50):
            if orch.get(r3.id).state.stage == "TESTING":
                break
            deadline.wait(0.05)
        assert orch.get(r3.id).state.stage == "TESTING"
        assert svc.get_workflow(r3.id)["status"] == "RUNNING"  # type: ignore[index]
    finally:
        test_gate.set()
        svc.wait_for_drives(timeout=10)
        svc.shutdown()
