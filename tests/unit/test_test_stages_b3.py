from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asf.agents.base import AgentRuntime
from asf.agents.test.agent import TestAgent
from asf.approval.models import ApprovalPolicy
from asf.contracts.models import AgentRequest, AgentResult, Artifact, RunMetrics
from asf.orchestrator.code_loop import CodeLoopPolicy
from asf.orchestrator.engine import AgentRegistry, Orchestrator, _attach_test_step_inputs
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.quality_routing import apply_quality_result
from asf.state_machine.machine import RunState
from asf.storage.memory import InMemoryStore
from asf.tools.changeset import ChangeSet
from asf.tools.ports import CommandResult, CommandSpec, SandboxResult
from asf.workflow.loader import load_workflow


class _RecordingSandbox:
    def __init__(self, fail_first_targeted: bool = False) -> None:
        self.calls: list[tuple[tuple[str, ...], ...]] = []
        self._fail_first_targeted = fail_first_targeted

    def run(
        self,
        commands: Any,
        changes: ChangeSet,
        ref: str,
        *,
        fail_fast: bool = True,
    ) -> SandboxResult:
        _ = (changes, ref, fail_fast)
        self.calls.append(tuple(cmd.argv for cmd in commands))
        results: list[CommandResult] = []
        failed = False
        for idx, cmd in enumerate(commands):
            if failed and fail_fast:
                results.append(
                    CommandResult(exit_code=-1, stdout="", stderr="", duration_ms=0, skipped=True)
                )
                continue
            if self._fail_first_targeted and idx == 0 and "::" in " ".join(cmd.argv):
                failed = True
                results.append(
                    CommandResult(
                        exit_code=1,
                        stdout="FAILED tests/unit/test_a.py::test_fail\n",
                        stderr="",
                        duration_ms=5,
                    )
                )
            else:
                results.append(
                    CommandResult(exit_code=0, stdout="1 passed", stderr="", duration_ms=5)
                )
        return SandboxResult(commands=tuple(results))


def _make_request(
    commands: list[Any],
    *,
    test_stage: str | None = None,
    previous_failed_nodes: list[str] | None = None,
) -> AgentRequest:
    task = Artifact(
        id="t1",
        type="TASK",
        name="Task",
        version="1",
        content={"text": "Task", "tasks": [{"id": "T1"}]},
        created_by="task",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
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
        name="Code",
        version="1",
        content={
            "text": "Code",
            "changeSet": {
                "changes": [{"path": "a.py", "operation": "create", "content": "x = 1\n"}]
            },
        },
        created_by="implement",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        metadata={
            "specArtifactId": "s1",
            "specVersion": "1",
            "planArtifactId": "p1",
            "planVersion": "1",
            "taskArtifactId": "t1",
            "taskVersion": "1",
            "taskItemId": "T1",
            "baseRef": "HEAD",
        },
    )
    inputs: dict[str, Any] = {"taskItemId": "T1"}
    if test_stage is not None:
        inputs["testStage"] = test_stage
    if previous_failed_nodes is not None:
        inputs["previousFailedNodes"] = previous_failed_nodes
    return AgentRequest(
        request_id="req-1",
        task_id="T1",
        project_id="p1",
        workflow_id="w1",
        agent_id="agent-test",
        input=inputs,
        artifacts=[task, code],
        context={"project": {"testCommands": commands}},
    )


def test_stage_filtering_runs_gate_then_full_never_ci_only() -> None:
    runtime = AgentRuntime(
        models={}, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC), new_id=lambda: "id-1"
    )
    commands = [
        {"argv": ["pytest", "-q", "tests/unit"], "stage": "gate"},
        {"argv": ["pytest", "-q", "tests/integration"], "stage": "full"},
        {"argv": ["pytest", "-q", "tests/e2e"], "stage": "ci-only"},
    ]
    sandbox = _RecordingSandbox()
    gate_res = TestAgent(runtime, sandbox).execute(_make_request(commands))
    assert gate_res.status == "SUCCESS"
    assert sandbox.calls[-1] == (("pytest", "-q", "tests/unit"),)
    assert "stage" not in gate_res.output

    full_res = TestAgent(runtime, sandbox).execute(_make_request(commands, test_stage="full"))
    assert full_res.status == "SUCCESS"
    assert sandbox.calls[-1] == (("pytest", "-q", "tests/integration"),)
    assert full_res.output["stage"] == "full"


def test_failed_nodes_extracted_and_rerun_first_fail_fast() -> None:
    runtime = AgentRuntime(
        models={}, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC), new_id=lambda: "id-1"
    )
    commands = [{"argv": ["python", "-m", "pytest", "-q", "tests/unit"], "stage": "gate"}]
    sandbox = _RecordingSandbox(fail_first_targeted=True)
    res = TestAgent(runtime, sandbox).execute(
        _make_request(commands, previous_failed_nodes=["tests/unit/test_a.py::test_fail"])
    )
    assert res.status == "SUCCESS"
    assert res.output["verdict"] == "FAIL"
    assert res.output["failedNodes"] == ["tests/unit/test_a.py::test_fail"]
    assert sandbox.calls[0] == (
        ("python", "-m", "pytest", "-q", "tests/unit/test_a.py::test_fail"),
        ("python", "-m", "pytest", "-q", "tests/unit"),
    )
    assert res.output["commands"][1]["skipped"] is True


def test_orchestrator_runs_full_stage_once_after_gate_passes() -> None:
    defn = load_workflow(Path("workflow-definitions/software-development.yaml"))
    engine = Orchestrator(
        defn,
        AgentRegistry(),
        clock=lambda: datetime(2026, 1, 1, tzinfo=UTC),
        new_id=lambda: "id-1",
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["reviewer"]),
        code_loop=CodeLoopPolicy(),
    )
    engine._event = lambda run, kind, msg, metadata=None: None  # type: ignore[method-assign]
    engine._linked_output = lambda run, step, result: True  # type: ignore[method-assign]
    engine._publish_artifacts = lambda run, result: None  # type: ignore[method-assign]
    engine._next_item = lambda run: False  # type: ignore[method-assign]

    step = next(s for s in defn.steps if s.id == "test")
    run = WorkflowExecution(
        id="run-1",
        task_id="T1",
        project_id="p1",
        state=RunState(stage=step.stage),
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        context={
            "project": {
                "testCommands": [
                    {"argv": ["pytest", "-q", "tests/unit"], "stage": "gate"},
                    {"argv": ["pytest", "-q", "tests/integration"], "stage": "full"},
                ]
            }
        },
    )
    metrics = RunMetrics(durationSeconds=0.1, revisionCount=0, attempt=1)
    gate_result = AgentResult(
        request_id="r1",
        agent_id="agent-test",
        status="SUCCESS",
        output={"verdict": "PASS", "stage": "gate"},
        artifacts=[],
        errors=[],
        metrics=metrics,
    )
    apply_quality_result(engine, run, step, gate_result)
    assert run.state.stage == step.stage
    assert run.context.get("_pendingFullTests") is True

    next_inputs: dict[str, Any] = {}
    _attach_test_step_inputs(step, run, next_inputs)
    assert next_inputs["testStage"] == "full"

    full_result = AgentResult(
        request_id="r2",
        agent_id="agent-test",
        status="SUCCESS",
        output={"verdict": "PASS", "stage": "full"},
        artifacts=[],
        errors=[],
        metrics=metrics,
    )
    apply_quality_result(engine, run, step, full_result)
    assert run.state.stage != step.stage
    assert "_pendingFullTests" not in run.context
    _ = CommandSpec
