"""S3 coverage tests: preflight_port, sandbox_python, sandbox_preflight, and ci_escalation."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from asf.approval.models import ApprovalPolicy
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.preflight_port import (
    NullPreflight,
    PreflightRequest,
    SandboxProviderPreflight,
    _resolve_base_url,
    run_driver_preflight,
)
from asf.orchestrator.sandbox_preflight import (
    check_provider_reachable,
    check_sandbox_python_preflight,
    escalate_sandbox_env_preflight,
)
from asf.storage.memory import InMemoryStore
from asf.tools.ports import CommandResult, SandboxResult
from asf.tools.sandbox_python import (
    command_executable,
    prepend_python_path,
    python_command_info,
    scan_missing_modules_chunk,
)
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from asf.workflow.loader import load_workflow

_ROOT = Path(__file__).resolve().parents[2]


def test_null_preflight_and_helpers_edge_cases(tmp_path: Path) -> None:
    null_pf = NullPreflight()
    req = PreflightRequest(
        run_id="r1",
        project_id="p1",
        project_profile={},
        test_commands=[["python", "-m", "pytest"]],
    )
    assert null_pf.check(req).ok is True

    class _Settings:
        def __init__(self, payload: Any) -> None:
            self._payload = payload

        def current(self) -> Any:
            return self._payload

    assert _resolve_base_url(req, None) == ""
    assert _resolve_base_url(req, _Settings("bad")) == ""
    assert _resolve_base_url(req, _Settings({"provider": "scripted"})) == ""
    assert _resolve_base_url(req, _Settings({"provider": "openai"})).startswith("https://")
    req_with_url = PreflightRequest(
        run_id="r1",
        project_id="p1",
        project_profile={},
        test_commands=[["python", "-m", "pytest"]],
        model_base_url="  http://127.0.0.1:9999  ",
    )
    assert _resolve_base_url(req_with_url, None) == "http://127.0.0.1:9999"


def test_sandbox_provider_preflight_truncated_and_no_missing_modules(tmp_path: Path) -> None:
    class _StubSandbox:
        def __init__(self, commands: tuple[CommandResult, ...]) -> None:
            self._commands = commands

        def run(self, commands, changes, ref, *, fail_fast=True) -> SandboxResult:  # noqa: ARG002
            return SandboxResult(commands=self._commands)

    req = PreflightRequest(
        run_id="r1",
        project_id="p1",
        project_profile={"repository": {"path": str(tmp_path)}},
        test_commands=[["python", "-m", "pytest"]],
    )
    sb_no_missing = _StubSandbox(
        (
            CommandResult(exit_code=0, stdout="/usr/bin/python", stderr="", duration_ms=1),
            CommandResult(exit_code=1, stdout="", stderr="AssertionError: x", duration_ms=1),
        )
    )
    res_ok = SandboxProviderPreflight(sandbox=sb_no_missing).check(req)
    assert res_ok.ok is True

    sb_trunc = _StubSandbox(
        (
            CommandResult(exit_code=0, stdout="/usr/bin/python", stderr="", duration_ms=1),
            CommandResult(
                exit_code=2,
                stdout="",
                stderr="",
                duration_ms=1,
                missing_modules=("fastapi",),
                missing_modules_truncated=True,
            ),
        )
    )
    res_fail = SandboxProviderPreflight(sandbox=sb_trunc).check(req)
    assert res_fail.ok is False
    assert "truncated" in res_fail.message


def test_run_driver_preflight_skips_when_absent_or_already_dispatched() -> None:
    class _FakeService:
        pass

    assert run_driver_preflight(_FakeService(), "r1") is True

    defn = load_workflow(_ROOT / "workflow-definitions" / "software-development.yaml")
    engine = Orchestrator(
        defn,
        AgentRegistry(),
        clock=lambda: datetime.now(UTC),
        new_id=lambda: str(uuid4()),
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
    )
    run = engine.start(task_id="T1", project_id="p1")
    with engine._edit(run.id) as edited:
        edited.in_flight = "token-1"

    class _SvcWithPreflight:
        _preflight = NullPreflight()
        _engine = engine

        def _workflow_status(self, _r: Any) -> str:
            return "WAITING"

    assert run_driver_preflight(_SvcWithPreflight(), run.id) is True
    with engine._edit(run.id) as edited:
        edited.in_flight = None
    assert run_driver_preflight(_SvcWithPreflight(), run.id) is True


def test_sandbox_python_helpers_and_chunk_truncation() -> None:
    assert command_executable("git", "/venv/bin/python", os.environ) == "git"
    assert command_executable("python", None, {"PATH": ""}) == "python"
    assert python_command_info("pytest", None, "", os.environ) == ("", "")
    assert python_command_info("python", "/v/py", "sandboxPython", os.environ) == (
        "/v/py",
        "sandboxPython",
    )
    env = prepend_python_path({"PATH": "/usr/bin"}, None)
    assert env["PATH"] == "/usr/bin"
    env2 = prepend_python_path({"PATH": f"/opt/bin{os.pathsep}/usr/bin"}, "/opt/bin/python")
    assert env2["PATH"].startswith("/opt/bin")

    seen: list[str] = []
    lines = "\n".join(f"No module named 'mod_{i}'" for i in range(40)).encode("utf-8")
    _, truncated = scan_missing_modules_chunk(lines, "", seen)
    assert truncated is True
    assert len(seen) == 32


def test_sandbox_preflight_direct_helpers() -> None:
    assert check_provider_reachable("") == (True, "")

    class _NoPytestSandbox:
        def run(self, commands, changes, ref, *, fail_fast=True) -> SandboxResult:  # noqa: ARG002
            raise AssertionError("should not run")

    assert check_sandbox_python_preflight(_NoPytestSandbox(), [["mvn", "test"]]) == (True, "")

    defn = WorkflowDefinition(
        id="t",
        name="T",
        version="1",
        steps=[
            WorkflowStepDef(
                id="spec",
                name="Spec",
                type="AGENT",
                stage="SPEC",
                agent_type="spec",
                requires_approval=True,
                produces=["SPEC"],
            )
        ],
    )
    engine = Orchestrator(
        defn,
        AgentRegistry(),
        clock=lambda: datetime.now(UTC),
        new_id=lambda: str(uuid4()),
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
    )
    run = engine.start(task_id="T1", project_id="p1")
    with engine._edit(run.id) as edited:
        from dataclasses import replace

        from asf.state_machine.graph import Edge
        from asf.state_machine.machine import RunState
        from asf.state_machine.triggers import Trigger

        edited.state = RunState(stage="SPEC_DRAFT", revisions=edited.state.revisions)
        custom_graph = engine._graph.__class__(
            stages=engine._graph.stages,
            edges=(*engine._graph.edges, Edge("SPEC_DRAFT", Trigger.ESCALATE, "SPEC_ESCALATED")),
            max_revisions=engine._graph.max_revisions,
        )
        token = engine._active_workflow.set(replace(engine._catalog.default, graph=custom_graph))
        try:
            escalate_sandbox_env_preflight(engine, edited, "Missing fastapi")
            assert edited.state.stage == "SPEC_ESCALATED"
        finally:
            engine._active_workflow.reset(token)

    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ok, msg = check_provider_reachable(f"http://127.0.0.1:{port}", timeout=0.2)
    assert ok is False
    assert f"127.0.0.1:{port}" in msg
