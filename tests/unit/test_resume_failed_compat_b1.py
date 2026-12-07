"""Tests for B1: resuming a FAILED run across compatible definition/policy changes."""

from __future__ import annotations

from itertools import count

import pytest

from asf.agents.base import AgentExecutionError, AgentRuntime
from asf.approval.models import ApprovalPolicy
from asf.contracts.models import AgentMetadata, Artifact
from asf.models.fake import ScriptedModelGateway
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.storage.memory import InMemoryStore
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.unit.test_agent_base import DummyAgent
from tests.unit.test_orchestrator import NOW


def _make_agent(name: str, art_type: str, content: dict, *, fail: bool = False) -> DummyAgent:
    ids = count(1)
    runtime = AgentRuntime(
        models=ScriptedModelGateway([]),
        clock=lambda: NOW,
        new_id=lambda: f"id-{name}-{next(ids)}",
    )

    def produce(request):
        if fail:
            raise AgentExecutionError("TEST_FAILED", "boom")
        artifact = Artifact(
            id=f"art-{name}-{next(ids)}",
            type=art_type,
            name=name,
            version="1",
            content=content,
            created_by=f"agent-{name}",
            created_at=NOW,
        )
        return {"summary": "done", "verdict": "PASS"}, [artifact]

    return DummyAgent(
        runtime,
        metadata=AgentMetadata(
            id=f"agent-{name}",
            name=name,
            type=name,
            version="1",
            status="IDLE",
        ),
        run_behavior=produce,
    )


def _two_step_def(*, test_timeout: int | None = 120) -> WorkflowDefinition:
    return WorkflowDefinition(
        id="wf-b1",
        name="B1 Workflow",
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
                timeout=test_timeout,
            ),
        ],
    )


def _registry(*, test_fail: bool) -> AgentRegistry:
    reg = AgentRegistry()
    reg.register(_make_agent("implement", "CODE", {"files": ["a.py"]}))
    if test_fail:
        reg.register(_make_agent("test", "TEST_REPORT", {}, fail=True))
    else:
        reg.register(_make_agent("test", "TEST_REPORT", {"verdict": "PASS", "passed": True}))
    return reg


def _make_failed_run(store: InMemoryStore) -> str:
    ids = count(1)
    orch = Orchestrator(
        definition=_two_step_def(test_timeout=120),
        registry=_registry(test_fail=True),
        store=store,
        clock=lambda: NOW,
        new_id=lambda: f"run-{next(ids)}",
    )
    run = orch.start(task_id="task-b1", project_id="proj-1", inputs={})
    run = orch.tick(run.id)  # IMPLEMENTING -> TESTING
    run = orch.tick(run.id)  # TESTING fails -> FAILED
    assert run.state.stage == "FAILED"
    return run.id


def test_resume_failed_succeeds_after_timeout_and_policy_change() -> None:
    store = InMemoryStore()
    failed_id = _make_failed_run(store)

    # Restart orchestrator with updated timeout (120 -> 7200) and approvalPolicy
    ids2 = count(1)
    orch2 = Orchestrator(
        definition=_two_step_def(test_timeout=7200),
        registry=_registry(test_fail=False),
        store=store,
        approval_policy=ApprovalPolicy(reviewers=["reviewer"]),
        clock=lambda: NOW,
        new_id=lambda: f"run-resumed-{next(ids2)}",
    )
    # Live _load must still enforce strict definition/policy check
    with pytest.raises(ValueError, match="differs"):
        orch2._load(failed_id)

    resumed = orch2.resume_failed(failed_id)
    assert resumed.state.stage == "TESTING"
    assert any("120 -> 7200" in note for note in resumed.recovery_notes)
    resumed_events = [
        o.event
        for o in resumed.observations
        if o.event and o.event.event_type == "WORKFLOW_RESUMED"
    ]
    assert resumed_events
    assert any("120 -> 7200" in d for d in resumed_events[-1].metadata["definitionDiffs"])

    finished = orch2.tick(resumed.id)
    assert finished.state.stage == "COMPLETED", f"errors={finished.errors}"


def test_resume_failed_rejects_removed_stage_with_run_again_hint() -> None:
    store = InMemoryStore()
    failed_id = _make_failed_run(store)

    only_impl = WorkflowDefinition(
        id="wf-b1",
        name="B1 Workflow",
        version="2",
        steps=[_two_step_def().steps[0]],
    )
    orch2 = Orchestrator(
        definition=only_impl,
        registry=_registry(test_fail=False),
        store=store,
        clock=lambda: NOW,
        new_id=lambda: "run-2",
    )
    with pytest.raises(ValueError, match="Run again"):
        orch2.resume_failed(failed_id)


def test_resume_failed_rejects_changed_completed_step() -> None:
    store = InMemoryStore()
    failed_id = _make_failed_run(store)

    changed_impl = WorkflowDefinition(
        id="wf-b1",
        name="B1 Workflow",
        version="2",
        steps=[
            WorkflowStepDef(
                id="implement-v2",
                name="Implement V2",
                type="AGENT",
                stage="IMPLEMENTING",
                agent_type="implement",
                requires_approval=False,
                produces=["CODE"],
            ),
            _two_step_def().steps[1],
        ],
    )
    orch2 = Orchestrator(
        definition=changed_impl,
        registry=_registry(test_fail=False),
        store=store,
        clock=lambda: NOW,
        new_id=lambda: "run-2",
    )
    with pytest.raises(ValueError, match="Run again"):
        orch2.resume_failed(failed_id)


def test_resume_failed_compat_without_syntax_gate_field() -> None:
    store = InMemoryStore()
    failed_id = _make_failed_run(store)
    stored = store.get_execution(failed_id)
    assert all("syntaxGate" not in (r.output or {}) for r in stored.results)

    orch2 = Orchestrator(
        definition=_two_step_def(),
        registry=_registry(test_fail=False),
        store=store,
        clock=lambda: NOW,
        new_id=lambda: "run-2",
    )
    resumed = orch2.resume_failed(failed_id)
    resumed = orch2.tick(resumed.id)
    assert resumed.state.stage == "COMPLETED"


def test_resume_failed_compat_with_partial_or_extra_syntax_gate_fields() -> None:
    store = InMemoryStore()
    failed_id = _make_failed_run(store)
    stored = store.get_execution(failed_id)
    updated_results = [
        r.model_copy(
            update={"output": {**(r.output or {}), "syntaxGate": {"checked": 1, "extra": True}}}
        )
        for r in stored.results
    ]
    stored.results = updated_results
    store.save_execution(stored)

    orch2 = Orchestrator(
        definition=_two_step_def(),
        registry=_registry(test_fail=False),
        store=store,
        clock=lambda: NOW,
        new_id=lambda: "run-3",
    )
    resumed = orch2.resume_failed(failed_id)
    resumed = orch2.tick(resumed.id)
    assert resumed.state.stage == "COMPLETED"


@pytest.mark.parametrize("bad_value", [None, "corrupted-string"], ids=["null", "wrong-type"])
def test_resume_failed_compat_with_null_or_wrong_type_syntax_gate(bad_value: object) -> None:
    store = InMemoryStore()
    failed_id = _make_failed_run(store)
    stored = store.get_execution(failed_id)
    updated_results = [
        r.model_copy(update={"output": {**(r.output or {}), "syntaxGate": bad_value}})
        for r in stored.results
    ]
    stored.results = updated_results
    store.save_execution(stored)

    orch2 = Orchestrator(
        definition=_two_step_def(),
        registry=_registry(test_fail=False),
        store=store,
        clock=lambda: NOW,
        new_id=lambda: "run-4",
    )
    resumed = orch2.resume_failed(failed_id)
    resumed = orch2.tick(resumed.id)
    assert resumed.state.stage == "COMPLETED"


@pytest.mark.parametrize(
    "context_patch",
    [{}, {"staticGate": None}, {"staticGate": "corrupted-string"}],
    ids=["absent", "null", "wrong-type"],
)
def test_resume_failed_compat_without_static_gate_and_with_null_wrong_type(
    context_patch: dict[str, object],
) -> None:
    store = InMemoryStore()
    failed_id = _make_failed_run(store)
    stored = store.get_execution(failed_id)
    stored.context.update(context_patch)
    store.save_execution(stored)

    orch2 = Orchestrator(
        definition=_two_step_def(),
        registry=_registry(test_fail=False),
        store=store,
        clock=lambda: NOW,
        new_id=lambda: "run-sg-compat",
    )
    resumed = orch2.resume_failed(failed_id)
    resumed = orch2.tick(resumed.id)
    assert resumed.state.stage == "COMPLETED"
