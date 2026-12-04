"""Tests for C3: CI feedback state machine, routing, and FixAgent CI_REPORT."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from asf.agents.base import AgentExecutionError, AgentRuntime
from asf.agents.fix.agent import FixAgent, FixSettings
from asf.agents.fix.compose import check_protected_ci_paths
from asf.agents.fix.prompts import FixPrompts
from asf.approval.models import ApprovalPolicy
from asf.approval.service import ApprovalService
from asf.contracts.models import AgentMetadata, AgentRequest, Artifact
from asf.integrations.hosting.ports import FailedJob
from asf.models.fake import ScriptedModelGateway
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.ci_escalation import CI_ESCALATED_STAGE, ci_escalation_graph
from asf.orchestrator.ci_feedback import handle_ci_gate_failure
from asf.orchestrator.ci_push_state import IntegrationContext
from asf.orchestrator.code_loop import FIX_STAGE, CodeLoopPolicy, loop_graph
from asf.state_machine import RunState, Trigger, allowed_triggers
from asf.state_machine.graph import build_graph
from asf.storage.memory import InMemoryApprovalRepository
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.fake import InMemoryRepository
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.unit.test_agent_base import DummyAgent
from tests.unit.test_orchestrator import NOW


def _code_loop_definition() -> WorkflowDefinition:
    return WorkflowDefinition(
        id="code-wf",
        name="Code Workflow",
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
                id="review",
                name="Review",
                type="AGENT",
                stage="REVIEWING",
                agent_type="review",
                requires_approval=False,
                consumes=["CODE"],
                produces=["CODE_REVIEW"],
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


def _make_orch(defn: WorkflowDefinition, *, with_loop: bool = True) -> Orchestrator:
    rt = AgentRuntime(models=ScriptedModelGateway([]), clock=lambda: NOW, new_id=lambda: "id-1")
    reg = AgentRegistry()
    for kind in ("implement", "review", "test", "fix"):
        reg.register(
            DummyAgent(
                rt,
                metadata=AgentMetadata(
                    id=f"agent-{kind}", name=kind, type=kind, version="1", status="IDLE"
                ),
                run_behavior=lambda req: ({"summary": "ok"}, []),
            )
        )
    ids = iter(f"id-{i}" for i in range(1, 50))
    return Orchestrator(
        defn,
        reg,
        clock=lambda: NOW,
        new_id=lambda: next(ids),
        approvals=ApprovalService(InMemoryApprovalRepository(), id_factory=lambda: next(ids)),
        approval_policy=ApprovalPolicy(reviewers=["reviewer"]),
        code_loop=CodeLoopPolicy(max_fixes=3) if with_loop else None,
    )


class _FakeCiProvider:
    def __init__(self, jobs: list[FailedJob], logs: dict[str, str], *, retrigger_ok: bool = True):
        self._jobs = jobs
        self._logs = logs
        self._retrigger_ok = retrigger_ok
        self.retriggered: list[str] = []

    def failed_jobs(self, *, branch: str = "", commit_sha: str = "") -> list[FailedJob]:
        return list(self._jobs)

    def job_log_tail(self, *, job_id: str, max_bytes: int = 65_536) -> str:
        return self._logs.get(job_id, "")

    def retrigger_pipeline(self, *, branch: str = "", commit_sha: str = "") -> bool:
        self.retriggered.append(commit_sha or branch)
        return self._retrigger_ok


def _make_run_at_testing(engine: Any, *, sha: str = "a" * 40) -> Any:
    run = engine.start(project_id="p1", task_id="t1")
    with engine._edit(run.id) as edited:
        edited.state = RunState(stage="TESTING", revisions={})
        edited.branch_name = "feat/x"
        edited.last_pushed_commit_sha = sha
        edited.task_order = ["T1"]
        edited.item_index = 0
        edited.artifacts["CODE"] = Artifact(
            id="code-1",
            type="CODE",
            name="code",
            version="1",
            content={
                "text": "code",
                "changeSet": {
                    "changes": [{"path": "src/app.py", "operation": "modify", "content": "x=1"}]
                },
            },
            created_by="agent-implement",
            created_at=NOW,
        )
    return engine.get(run.id)


def test_ci_graph_attaches_ci_fix_and_retrigger_for_code_loop() -> None:
    defn = _code_loop_definition()
    base = loop_graph(build_graph(defn), defn, CodeLoopPolicy(max_fixes=2))
    graph = ci_escalation_graph(base, defn)
    assert CI_ESCALATED_STAGE in {s.name for s in graph.stages}
    assert Trigger.CI_FIX.value in allowed_triggers(graph, "TESTING")
    assert set(allowed_triggers(graph, CI_ESCALATED_STAGE)) == {
        "RESUME",
        "RETRIGGER",
        "CI_FIX",
        "CANCEL",
        "FAIL",
    }


def test_ci_code_failure_routes_to_fix_then_no_progress() -> None:
    orch = _make_orch(_code_loop_definition())
    run = _make_run_at_testing(orch)
    with orch._edit(run.id) as edited:
        edited.context["project"] = {"ci": {"allowRetrigger": True}}
    provider = _FakeCiProvider(
        [FailedJob(id="j1", name="unit", url="https://ci/1", failure_reason="pytest failed")],
        {"j1": "FAILED src/app.py::test_add - AssertionError"},
    )
    ctx = IntegrationContext(repo_path=Path("."), worktree_path=Path("."), provider=provider)
    gate = SimpleNamespace(
        commit_sha="a" * 40,
        code="CI_FAILED",
        message="CI failed",
        checks=(SimpleNamespace(name="unit", status="completed", conclusion="failure"),),
    )
    with orch._edit(run.id) as edited:
        handle_ci_gate_failure(orch, edited, ctx, gate)
    updated = orch.get(run.id)
    assert updated.state.stage == FIX_STAGE
    assert "CI_REPORT" in updated.artifacts
    assert updated.context["_ciFixAttempts"] == 1

    with orch._edit(run.id) as edited:
        edited.state = RunState(stage="TESTING", revisions=edited.state.revisions)
        handle_ci_gate_failure(orch, edited, ctx, gate)
    escalated = orch.get(run.id)
    assert escalated.state.stage == CI_ESCALATED_STAGE
    assert any(
        obs.event and obs.event.metadata.get("reason") == "CI_NO_PROGRESS"
        for obs in escalated.observations
    )


def test_ci_infra_retriggers_up_to_cap_then_escalates() -> None:
    orch = _make_orch(_code_loop_definition())
    run = _make_run_at_testing(orch)
    with orch._edit(run.id) as edited:
        edited.context["project"] = {"ci": {"allowRetrigger": True}}
    provider = _FakeCiProvider(
        [
            FailedJob(
                id="j1",
                name="unit",
                url="https://ci/2",
                failure_reason="runner system failure",
            )
        ],
        {"j1": "runner system failure"},
    )
    ctx = IntegrationContext(repo_path=Path("."), worktree_path=Path("."), provider=provider)
    gate = SimpleNamespace(commit_sha="b" * 40, code="CI_FAILED", message="CI failed", checks=())

    for expected_count in (1, 2):
        with orch._edit(run.id) as edited:
            handle_ci_gate_failure(orch, edited, ctx, gate)
        assert orch.get(run.id).context["_ciRetriggers"] == expected_count
        assert orch.get(run.id).state.stage == "TESTING"
    with orch._edit(run.id) as edited:
        handle_ci_gate_failure(orch, edited, ctx, gate)
    assert orch.get(run.id).state.stage == CI_ESCALATED_STAGE


def test_ci_config_escalates_immediately() -> None:
    orch = _make_orch(_code_loop_definition())
    run = _make_run_at_testing(orch)
    with orch._edit(run.id) as edited:
        edited.context["project"] = {"ci": {"allowRetrigger": True}}
    provider = _FakeCiProvider(
        [FailedJob(id="j1", name="lint", url="https://ci/3", failure_reason="yaml syntax error")],
        {"j1": "yaml syntax error in .github/workflows/ci.yml"},
    )
    ctx = IntegrationContext(repo_path=Path("."), worktree_path=Path("."), provider=provider)
    gate = SimpleNamespace(commit_sha="c" * 40, code="CI_FAILED", message="CI failed", checks=())
    with orch._edit(run.id) as edited:
        handle_ci_gate_failure(orch, edited, ctx, gate)
    escalated = orch.get(run.id)
    assert escalated.state.stage == CI_ESCALATED_STAGE
    ev = [
        obs.event
        for obs in escalated.observations
        if obs.event and obs.event.event_type == "WORKFLOW_ESCALATED"
    ][-1]
    assert ev.metadata["reason"] == "CI_CONFIG"
    assert ev.metadata["suggestedActions"]


def test_fix_agent_accepts_ci_report_and_blocks_protected_paths() -> None:
    req_blocked = AgentRequest(
        request_id="req-1",
        agent_id="agent-fix",
        task_id="t1",
        project_id="p1",
        workflow_id="wf-1",
        input={"taskItemId": "T1", "ref": "main"},
        context={"project": {"ci": {"autoFixPipelineConfig": False}}},
    )
    cs = ChangeSet(
        changes=[FileChange(path=".github/workflows/ci.yml", operation="modify", content="x")]
    )
    with pytest.raises(AgentExecutionError, match="protected CI/pipeline"):
        check_protected_ci_paths(req_blocked, cs)

    req_allowed = AgentRequest(
        request_id="req-2",
        agent_id="agent-fix",
        task_id="t1",
        project_id="p1",
        workflow_id="wf-1",
        input={"taskItemId": "T1", "ref": "main"},
        context={"project": {"ci": {"autoFixPipelineConfig": True}}},
    )
    check_protected_ci_paths(req_allowed, cs)

    repo = InMemoryRepository({"main": {"src/app.py": "x = 1\n"}})
    runtime = AgentRuntime(
        models=ScriptedModelGateway([]),
        clock=lambda: datetime.now(UTC),
        new_id=lambda: "id-1",
    )
    agent = FixAgent(
        runtime,
        repo,
        FixSettings(
            prompts=FixPrompts("Return a complete replacement ChangeSet"), edit_format="json"
        ),
    )
    spec = Artifact(
        id="s1",
        type="SPEC",
        name="s",
        version="1",
        content={"text": "s"},
        created_by="a",
        created_at=NOW,
    )
    plan = Artifact(
        id="p1",
        type="PLAN",
        name="p",
        version="1",
        content={"text": "p"},
        created_by="a",
        created_at=NOW,
        metadata={"specArtifactId": "s1", "specVersion": "1"},
    )
    task = Artifact(
        id="t1",
        type="TASK",
        name="t",
        version="1",
        content={
            "text": json.dumps(
                {
                    "tasks": [
                        {
                            "id": "T1",
                            "title": "t",
                            "description": "d",
                            "expectedFiles": ["src/app.py"],
                        }
                    ]
                }
            )
        },
        created_by="a",
        created_at=NOW,
        metadata={
            "specArtifactId": "s1",
            "specVersion": "1",
            "planArtifactId": "p1",
            "planVersion": "1",
        },
    )
    code = Artifact(
        id="c1",
        type="CODE",
        name="c",
        version="1",
        content={
            "text": "code",
            "changeSet": {
                "changes": [{"path": "src/app.py", "operation": "modify", "content": "x = 2\n"}]
            },
        },
        created_by="a",
        created_at=NOW,
        metadata={
            "baseRef": "main",
            "taskItemId": "T1",
            "specArtifactId": "s1",
            "specVersion": "1",
            "planArtifactId": "p1",
            "planVersion": "1",
            "taskArtifactId": "t1",
            "taskVersion": "1",
        },
    )
    ci_report = Artifact(
        id="ci1",
        type="CI_REPORT",
        name="ci",
        version="1",
        content={"text": "<untrusted_ci_log>\nFAILED\n</untrusted_ci_log>"},
        created_by="ci-gate",
        created_at=NOW,
        metadata={"codeArtifactId": "c1", "codeVersion": "1", "taskItemId": "T1"},
    )
    issues = agent._check(
        AgentRequest(
            request_id="req-3",
            agent_id="agent-fix",
            task_id="t1",
            project_id="p1",
            workflow_id="wf-1",
            input={"taskItemId": "T1", "ref": "main"},
            artifacts=[spec, plan, task, code, ci_report],
        )
    )
    assert issues == []
