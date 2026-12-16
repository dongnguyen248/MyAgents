from __future__ import annotations

import logging
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from asf.agents.base import AgentRuntime
from asf.agents.test.agent import TestAgent
from asf.approval.models import ApprovalPolicy
from asf.common.constants.errors import BlockedReason
from asf.configuration.platform import RetryPolicySettings
from asf.contracts.models import AgentRequest, AgentResult, Artifact, PlatformError, RunMetrics
from asf.orchestrator.code_loop import TEST_ESCALATED_STAGE, CodeLoopPolicy
from asf.orchestrator.engine import AgentRegistry, Orchestrator
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.quality_routing import apply_quality_result
from asf.orchestrator.run_report import _completed_risk_note, _verification_summary
from asf.state_machine.machine import RunState
from asf.storage.memory import InMemoryStore
from asf.tools.fake import ScriptedSandbox
from asf.tools.local import LocalSandbox, SandboxSettings
from asf.tools.ports import CommandResult
from asf.workflow.loader import load_workflow


def _request(commands: list[Any]) -> AgentRequest:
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
    return AgentRequest(
        request_id="req-1",
        task_id="T1",
        project_id="p1",
        workflow_id="w1",
        agent_id="agent-test",
        input={"taskItemId": "T1"},
        artifacts=[task, code],
        context={"project": {"testCommands": commands}},
    )


def test_fake_timeout_emits_timeout_report_with_redacted_partial_output() -> None:
    runtime = AgentRuntime(
        models={}, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC), new_id=lambda: "id-1"
    )
    secret = "ghp_" + "0" * 36
    sandbox = ScriptedSandbox(
        {
            ("pytest", "-q"): CommandResult(
                exit_code=-1,
                stdout=f"tests/unit/test_slow.py::test_hang\ntoken={secret}\n",
                stderr="",
                duration_ms=5100,
                timed_out=True,
            ),
            ("npm", "test"): CommandResult(
                exit_code=-1, stdout="", stderr="", duration_ms=0, skipped=True
            ),
        }
    )
    res = TestAgent(runtime, sandbox).execute(
        _request(
            [
                {"argv": ["pytest", "-q"], "timeoutSeconds": 5},
                {"argv": ["npm", "test"], "timeoutSeconds": 10},
            ]
        )
    )
    assert res.status == "SUCCESS", res.errors
    report = res.artifacts[0].content["report"]
    assert report["verdict"] == "TIMEOUT"
    assert report["timedOutCommand"] == "pytest -q"
    assert report["skippedCommands"] == ["npm test"]
    assert report["lastRunningTest"] == "tests/unit/test_slow.py::test_hang"
    assert "0" * 36 not in report["commands"][0]["stdout"]


def test_real_local_sandbox_timeout_kills_process_and_captures_partial_stdout(
    tmp_path: Path,
) -> None:
    runtime = AgentRuntime(
        models={}, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC), new_id=lambda: "id-1"
    )
    script = (
        "import sys, time; print('tests/unit/test_real.py::test_sleep', flush=True); time.sleep(15)"
    )
    started = time.monotonic()
    sandbox = LocalSandbox(
        tmp_path,
        settings=SandboxSettings(python_executable=sys.executable, python_source="explicit"),
    )
    res = TestAgent(runtime, sandbox).execute(
        _request(
            [
                {"argv": ["python", "-c", script], "timeoutSeconds": 5},
                {"argv": ["python", "-c", "print('after')"], "timeoutSeconds": 5},
            ]
        )
    )
    elapsed = time.monotonic() - started
    assert elapsed < 12.0
    assert res.status == "SUCCESS", res.errors
    report = res.artifacts[0].content["report"]
    assert report["verdict"] == "TIMEOUT"
    assert report["commands"][0]["timedOut"] is True
    assert report["commands"][1]["skipped"] is True
    assert report["lastRunningTest"] == "tests/unit/test_real.py::test_sleep"


def test_timeout_report_escalates_to_test_escalated_without_burning_fix_budget(
    tmp_path: Path,
) -> None:
    _ = tmp_path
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
    engine._publish_artifacts = lambda run, result: run.artifacts.update(  # type: ignore[method-assign]
        {a.type: a for a in result.artifacts}
    )
    engine._request_fix = lambda run: pytest.fail("must not request fix on timeout")  # type: ignore[method-assign]

    step = next(s for s in defn.steps if s.id == "test")
    run = WorkflowExecution(
        id="run-1",
        task_id="T1",
        project_id="p1",
        state=RunState(stage=step.stage),
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        context={"project": {"testCommands": [["pytest", "-q"]]}},
    )
    report_artifact = Artifact(
        id="rep-1",
        type="TEST_REPORT",
        name="Test report",
        version="1",
        content={
            "report": {
                "verdict": "TIMEOUT",
                "timedOutCommand": "pytest -q",
                "commands": [{"argv": ["pytest", "-q"], "timedOut": True, "exitCode": -1}],
            }
        },
        created_by="test",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        metadata={},
    )
    result = AgentResult(
        request_id="req-1",
        agent_id="agent-test",
        status="SUCCESS",
        output={
            "verdict": "TIMEOUT",
            "timedOutCommand": "pytest -q",
            "timeoutSeconds": 300,
            "durationMs": 300100,
            "lastRunningTest": "tests/test_a.py::test_b",
        },
        artifacts=[report_artifact],
        errors=[],
        metrics=RunMetrics(
            durationSeconds=0.1,
            revisionCount=0,
            attempt=1,
        ),
    )
    events: list[tuple[str, dict[str, Any] | None]] = []
    engine._event = lambda r, kind, msg, metadata=None: events.append((kind, metadata))  # type: ignore[method-assign]
    apply_quality_result(engine, run, step, result)
    assert run.state.stage == TEST_ESCALATED_STAGE
    assert not run.state.revisions
    assert events[-1][0] == "WORKFLOW_ESCALATED"
    assert events[-1][1] is not None
    assert events[-1][1]["reason"] == BlockedReason.TEST_TIMEOUT.value
    assert _completed_risk_note("TIMEOUT").startswith("Test command timed out")
    summary = _verification_summary(run)
    assert summary[0]["outcome"] == "TIMEOUT"


def test_command_timeout_retry_on_warns_and_caps_at_one(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        policy = RetryPolicySettings(max_attempts=4, retry_on=["COMMAND_TIMEOUT"])
    assert any("COMMAND_TIMEOUT" in rec.message for rec in caplog.records)

    engine = Orchestrator.__new__(Orchestrator)
    engine._now = lambda: datetime(2026, 1, 1, tzinfo=UTC)  # type: ignore[method-assign]
    engine._effective_retry_policy = lambda step: policy  # type: ignore[method-assign]
    engine._event = lambda run, kind, msg, metadata=None: None  # type: ignore[method-assign]

    defn = load_workflow(Path("workflow-definitions/software-development.yaml"))
    run = WorkflowExecution(
        id="run-2",
        task_id="T1",
        project_id="p1",
        state=RunState(stage="TEST"),
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        context={},
    )
    step = next(s for s in defn.steps if s.id == "test")
    err = PlatformError(
        code="COMMAND_TIMEOUT",
        message="timed out",
        category="INTEGRATION",
        retryable=True,
        timestamp=datetime(2026, 1, 1, tzinfo=UTC),
    )
    res = AgentResult(
        request_id="r",
        agent_id="test",
        status="FAILED",
        output={},
        errors=[err],
        metrics=RunMetrics(durationSeconds=0.1, revisionCount=0, attempt=1),
    )
    assert engine._retry(run, step, res) is True
    assert engine._retry(run, step, res) is False
