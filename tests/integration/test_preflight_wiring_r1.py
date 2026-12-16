"""Integration tests for R1: PreflightPort wired before the first model dispatch."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.agents.base import AgentRuntime
from asf.agents.spec.factory import build_spec_agent
from asf.api.demo import DemoFactoryService
from asf.api.service.escalation_ops import retest_escalated_run
from asf.approval.models import ApprovalPolicy
from asf.configuration.loader import load_platform_config
from asf.contracts.models import ModelRequest, ModelResponse
from asf.models.ports import ModelGateway
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.preflight_port import (
    PreflightPort,
    PreflightRequest,
    SandboxProviderPreflight,
)
from asf.storage.memory import InMemoryStore
from asf.tools.ports import CommandResult, CommandSpec, SandboxPort, SandboxResult
from asf.workflow.loader import load_workflow

_ROOT = Path(__file__).resolve().parents[2]


class _SpyGateway(ModelGateway):
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        return ModelResponse.model_construct(content="{}")


class _MissingFastapiSandbox(SandboxPort):
    def __init__(self, interpreter: str = "/fake/venv/bin/python") -> None:
        self.calls = 0
        self.fixed = False
        self._interpreter = interpreter

    def run(
        self,
        commands: list[CommandSpec] | Any,
        changes: Any,
        ref: str,
        *,
        fail_fast: bool = True,
    ) -> SandboxResult:
        self.calls += 1
        if self.fixed:
            return SandboxResult(
                commands=(
                    CommandResult(exit_code=0, stdout=self._interpreter, stderr="", duration_ms=1),
                    CommandResult(
                        exit_code=0, stdout="10 tests collected\n", stderr="", duration_ms=1
                    ),
                )
            )
        return SandboxResult(
            commands=(
                CommandResult(exit_code=0, stdout=self._interpreter, stderr="", duration_ms=1),
                CommandResult(
                    exit_code=2,
                    stdout="",
                    stderr="ModuleNotFoundError: No module named 'fastapi'\n",
                    duration_ms=1,
                ),
            )
        )


class _HealthySandbox(SandboxPort):
    def __init__(self, interpreter: str = "/fake/venv/bin/python") -> None:
        self.calls = 0
        self._interpreter = interpreter

    def run(
        self,
        commands: list[CommandSpec] | Any,
        changes: Any,
        ref: str,
        *,
        fail_fast: bool = True,
    ) -> SandboxResult:
        self.calls += 1
        return SandboxResult(
            commands=(
                CommandResult(exit_code=0, stdout=self._interpreter, stderr="", duration_ms=1),
                CommandResult(
                    exit_code=0,
                    stdout="10 tests collected\n",
                    stderr="",
                    duration_ms=1,
                ),
            )
        )


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _build_service(
    tmp_path: Path,
    *,
    sandbox: SandboxPort,
    base_url: str | None = None,
    agent_base_urls: dict[str, str] | None = None,
    technologies: list[str] | None = None,
    test_commands: list[list[str]] | None = None,
) -> tuple[DemoFactoryService, _SpyGateway, Orchestrator]:
    platform = load_platform_config(_ROOT / "config")
    definition = load_workflow(_ROOT / "workflow-definitions" / "software-development.yaml")
    gateway = _SpyGateway()
    runtime = AgentRuntime(
        models=gateway,
        clock=lambda: datetime.now(UTC),
        new_id=lambda: "req-1",
    )
    registry = AgentRegistry()
    spec_agent = build_spec_agent(runtime, platform, _ROOT / "templates")
    registry.register(spec_agent)

    proj: dict[str, Any] = {
        "id": "myagent",
        "name": "MyAgent",
        "workflow": "software-development",
        "status": "ACTIVE",
        "technologies": technologies or ["python"],
        "configuration": {"testCommands": test_commands or [["python", "-m", "pytest", "-q"]]},
        "repository": {"path": str(tmp_path)},
    }

    engine = Orchestrator(
        definition,
        registry,
        clock=lambda: datetime.now(UTC),
        new_id=lambda: str(uuid4()),
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
    )

    class _ModelSettingsStub:
        def current(self) -> dict[str, Any]:
            return {"provider": "custom", "baseUrl": base_url or ""}

        def effective_settings(self, agent: str | None = None) -> dict[str, Any]:
            base = (agent_base_urls or {}).get(str(agent), base_url or "")
            return {"provider": "custom", "baseUrl": base}

    preflight: PreflightPort = SandboxProviderPreflight(
        sandbox=sandbox,
        model_settings=_ModelSettingsStub(),
    )
    service = DemoFactoryService(
        engine,
        projects={"myagent": proj},
        projects_dir=tmp_path / "projects",
    )
    service._preflight = preflight
    return service, gateway, engine


def test_preflight_blocks_missing_fastapi_with_zero_model_calls(tmp_path: Path) -> None:
    sandbox = _MissingFastapiSandbox()
    service, gateway, engine = _build_service(tmp_path, sandbox=sandbox)
    run = service.start_run(
        task_id="T1", project_id="myagent", inputs={"spec": {"requirement": "Add ping"}}
    )
    service._drive(run.id)
    service._invalidate_runs_cache()
    view = service.get_workflow(run.id)
    assert view is not None
    assert view["status"] == "ESCALATED"
    assert gateway.calls == 0

    stored = engine.get(run.id)
    assert stored.attempts.get("fix", 0) == 0
    events = [
        obs.event
        for obs in stored.observations
        if obs.event is not None and obs.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert events
    meta = events[-1].metadata
    assert meta["reason"] == "ENV_FAILURE"
    assert "fastapi" in meta["missingModules"]
    assert meta["interpreter"] == "/fake/venv/bin/python"
    assert meta["suggestedActions"]


def test_preflight_blocks_unreachable_provider_with_zero_model_calls(tmp_path: Path) -> None:
    port = _unused_port()
    sandbox = _HealthySandbox()
    service, gateway, engine = _build_service(
        tmp_path, sandbox=sandbox, base_url=f"http://127.0.0.1:{port}"
    )
    run = service.start_run(
        task_id="T1", project_id="myagent", inputs={"spec": {"requirement": "Add ping"}}
    )
    service._drive(run.id)
    view = service.get_workflow(run.id)
    assert view is not None
    assert view["status"] == "ESCALATED"
    assert gateway.calls == 0

    stored = engine.get(run.id)
    events = [
        obs.event
        for obs in stored.observations
        if obs.event is not None and obs.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert events
    meta = events[-1].metadata
    assert meta["reason"] == "PROVIDER_UNREACHABLE"
    assert meta["hostPort"] == f"127.0.0.1:{port}"
    assert meta["suggestedActions"]


def test_preflight_passes_and_dispatches_model_when_env_ready(tmp_path: Path) -> None:
    sandbox = _HealthySandbox()
    service, gateway, _ = _build_service(tmp_path, sandbox=sandbox)
    run = service.start_run(
        task_id="T1", project_id="myagent", inputs={"spec": {"requirement": "Add ping"}}
    )
    service._drive(run.id)
    assert gateway.calls >= 1


def test_preflight_skips_python_check_for_java_project(tmp_path: Path) -> None:
    sandbox = _MissingFastapiSandbox()
    service, gateway, _ = _build_service(
        tmp_path,
        sandbox=sandbox,
        technologies=["java"],
        test_commands=[["mvn", "test"]],
    )
    run = service.start_run(
        task_id="T1", project_id="myagent", inputs={"spec": {"requirement": "Add ping"}}
    )
    service._drive(run.id)
    assert sandbox.calls == 0
    assert gateway.calls >= 1


def test_preflight_caches_pass_until_lockfile_changes(tmp_path: Path) -> None:
    lock_file = tmp_path / "requirements.lock"
    lock_file.write_text("fastapi==0.115.0\n", encoding="utf-8")
    now = [1000.0]
    sandbox = _HealthySandbox()
    preflight = SandboxProviderPreflight(sandbox=sandbox, clock=lambda: now[0])
    req = PreflightRequest(
        run_id="r1",
        project_id="myagent",
        project_profile={"repository": {"path": str(tmp_path)}},
        test_commands=[["python", "-m", "pytest", "-q"]],
    )
    assert preflight.check(req).ok is True
    assert sandbox.calls == 1

    now[0] = 1060.0
    assert preflight.check(req).ok is True
    assert sandbox.calls == 1

    lock_file.write_text("fastapi==0.116.0\n", encoding="utf-8")
    assert preflight.check(req).ok is True
    assert sandbox.calls == 2


def test_retest_works_after_preflight_env_escalation(tmp_path: Path) -> None:
    sandbox = _MissingFastapiSandbox()
    service, _, engine = _build_service(tmp_path, sandbox=sandbox)
    service._drive_in_background = lambda _run_id: None
    run = service.start_run(
        task_id="T1", project_id="myagent", inputs={"spec": {"requirement": "Add ping"}}
    )
    service._drive(run.id)
    assert engine.get(run.id).state.stage == "SPEC_ESCALATED"

    sandbox.fixed = True
    retested = retest_escalated_run(service, run.id, reason="Installed extras")
    assert retested is not None
    assert retested["status"] == "RUNNING"


@contextmanager
def _listening_port() -> Iterator[str]:
    """A port that accepts TCP connections without speaking HTTP."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        yield f"http://127.0.0.1:{server.getsockname()[1]}"


def test_preflight_checks_the_endpoint_the_first_agent_will_use(tmp_path: Path) -> None:
    """A stale shared baseUrl must not block a run whose agent has a live profile."""
    stale = f"http://127.0.0.1:{_unused_port()}"
    sandbox = _HealthySandbox()
    with _listening_port() as live:
        service, gateway, engine = _build_service(
            tmp_path,
            sandbox=sandbox,
            base_url=stale,
            agent_base_urls={"spec": live},
        )
        run = service.start_run(
            task_id="T1", project_id="myagent", inputs={"spec": {"requirement": "Add ping"}}
        )
        service._drive(run.id)
        assert gateway.calls >= 1
        assert service.get_workflow(run.id)["status"] != "ESCALATED"
        reasons = [
            obs.event.metadata.get("reason")
            for obs in engine.get(run.id).observations
            if obs.event is not None and obs.event.event_type == "WORKFLOW_ESCALATED"
        ]
        assert reasons == []


def test_preflight_reports_the_agent_endpoint_when_that_one_is_down(tmp_path: Path) -> None:
    """The endpoint named in the escalation is the one the agent would have called."""
    dead = f"http://127.0.0.1:{_unused_port()}"
    sandbox = _HealthySandbox()
    with _listening_port() as live:
        service, gateway, engine = _build_service(
            tmp_path,
            sandbox=sandbox,
            base_url=live,
            agent_base_urls={"spec": dead},
        )
        run = service.start_run(
            task_id="T1", project_id="myagent", inputs={"spec": {"requirement": "Add ping"}}
        )
        service._drive(run.id)
        assert gateway.calls == 0
        assert service.get_workflow(run.id)["status"] == "ESCALATED"
        events = [
            obs.event
            for obs in engine.get(run.id).observations
            if obs.event is not None and obs.event.event_type == "WORKFLOW_ESCALATED"
        ]
        assert events[-1].metadata["reason"] == "PROVIDER_UNREACHABLE"
        assert events[-1].metadata["hostPort"] == dead.removeprefix("http://")
