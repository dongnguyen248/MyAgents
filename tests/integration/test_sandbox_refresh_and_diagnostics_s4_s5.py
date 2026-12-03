"""S4 & S5 integration tests: config refresh on Retest, duplicate YAML key, diagnostics, cache."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from fastapi.testclient import TestClient

from asf.api.app import create_app
from asf.api.demo import (
    DemoFactoryService,
    _profile_sandbox_settings,
    _reload_project_test_configuration,
)
from asf.api.service.escalation_ops import retest_escalated_run
from asf.approval.models import ApprovalPolicy
from asf.configuration.errors import ConfigError
from asf.configuration.loader import load_projects
from asf.contracts.models import Artifact
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.env_failure import classify_test_env_failure_details
from asf.orchestrator.preflight_port import (
    SandboxProviderPreflight,
    run_driver_preflight,
)
from asf.storage.memory import InMemoryStore
from asf.tools.local import LocalWorkspace
from asf.tools.ports import CommandResult, SandboxResult
from asf.workflow.loader import load_workflow

_ROOT = Path(__file__).resolve().parents[2]


def _write_project_yaml(projects_dir: Path, sandbox_python: str | None) -> None:
    cfg_lines = ["  testCommands:", "    - - python", "      - -m", "      - pytest", "      - -q"]
    if sandbox_python is not None:
        cfg_lines.append(f"  sandboxPython: {sandbox_python}")
    yaml_text = "\n".join(
        [
            "id: p1",
            "name: P1",
            "description: Test project",
            "repository:",
            "  provider: github",
            "technology:",
            "  backend:",
            "    - python",
            "workflow: software-development",
            "configuration:",
            *cfg_lines,
            "status: ACTIVE",
            "",
        ]
    )
    (projects_dir / "p1.yaml").write_text(yaml_text, encoding="utf-8")


def test_duplicate_configuration_key_in_yaml_raises_clear_error(tmp_path: Path) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    bad_yaml = (
        "id: myagent\n"
        "name: MyAgent\n"
        "workflow: software-development\n"
        "configuration:\n"
        "  testCommands:\n"
        "    - [python, -m, pytest, -q]\n"
        "configuration:\n"
        "  sandboxPython: backend\n"
        "status: ACTIVE\n"
    )
    (projects_dir / "myagent.yaml").write_text(bad_yaml, encoding="utf-8")
    with pytest.raises(ConfigError, match="duplicate key 'configuration'"):
        load_projects(projects_dir)


def test_retest_refreshes_sandbox_python_invalidates_cache_and_logs_preflight_ok(
    tmp_path: Path,
) -> None:
    from functools import partial

    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    _write_project_yaml(projects_dir, None)

    loaded = load_projects(projects_dir)
    defn = load_workflow(_ROOT / "workflow-definitions" / "software-development.yaml")
    engine = Orchestrator(
        defn,
        AgentRegistry(),
        clock=lambda: datetime.now(UTC),
        new_id=lambda: str(uuid4()),
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
    )
    workspace = LocalWorkspace(
        {"p1": tmp_path},
        sandbox_settings={"p1": _profile_sandbox_settings(loaded["p1"])},
    )

    class _DynamicSandbox:
        def __init__(self) -> None:
            self.calls = 0

        def run(self, commands, changes, ref, *, fail_fast=True) -> SandboxResult:  # noqa: ARG002
            self.calls += 1
            cfg = workspace.current_sandbox_settings()
            if cfg is not None and cfg.python_executable == sys.executable:
                return SandboxResult(
                    commands=(
                        CommandResult(exit_code=0, stdout=sys.executable, stderr="", duration_ms=1),
                        CommandResult(exit_code=0, stdout="5 collected", stderr="", duration_ms=1),
                    )
                )
            return SandboxResult(
                commands=(
                    CommandResult(
                        exit_code=0, stdout="D:\\anaconda3\\python.exe", stderr="", duration_ms=1
                    ),
                    CommandResult(
                        exit_code=2,
                        stdout="",
                        stderr="ModuleNotFoundError: No module named 'fastapi'\n",
                        duration_ms=1,
                    ),
                )
            )

    sandbox = _DynamicSandbox()
    service = DemoFactoryService(
        engine,
        projects={"p1": loaded["p1"].to_contract()},
        projects_dir=projects_dir,
    )
    service._drive_in_background = lambda _run_id: None
    service._reload_test_configuration = partial(
        _reload_project_test_configuration, service, workspace, projects_dir
    )
    service._preflight = SandboxProviderPreflight(sandbox=sandbox, workspace=workspace)

    run = service.start_run(task_id="T1", project_id="p1", inputs={"spec": {"requirement": "x"}})
    assert run_driver_preflight(service, run.id) is False
    assert engine.get(run.id).state.stage == "SPEC_ESCALATED"
    assert sandbox.calls == 1

    # Fail must not be cached; updating YAML and calling Retest refreshes sandboxPython & passes.
    _write_project_yaml(projects_dir, sys.executable)
    retest_escalated_run(service, run.id, reason="Added sandboxPython")
    refreshed = engine.get(run.id)
    assert any(
        obs.event is not None and obs.event.event_type == "CONFIG_REFRESHED"
        for obs in refreshed.observations
    )
    assert run_driver_preflight(service, run.id) is True
    assert sandbox.calls == 2
    after_ok = engine.get(run.id)
    assert any(
        obs.event is not None
        and obs.event.event_type == "SANDBOX_PREFLIGHT_OK"
        and obs.event.metadata.get("interpreter") == sys.executable
        for obs in after_ok.observations
    )


def test_sandbox_diagnostics_route_returns_interpreter_modules_and_warnings(
    tmp_path: Path,
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    _write_project_yaml(projects_dir, sys.executable)
    loaded = load_projects(projects_dir)
    defn = load_workflow(_ROOT / "workflow-definitions" / "software-development.yaml")
    engine = Orchestrator(
        defn,
        AgentRegistry(),
        clock=lambda: datetime.now(UTC),
        new_id=lambda: str(uuid4()),
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
    )
    service = DemoFactoryService(
        engine,
        projects={"p1": {**loaded["p1"].to_contract(), "repository": {"path": str(tmp_path)}}},
        projects_dir=projects_dir,
    )
    app = create_app(service)
    client = TestClient(app)

    assert client.get("/projects/missing/sandbox/diagnostics").status_code == 404
    res = client.get("/projects/p1/sandbox/diagnostics")
    assert res.status_code == 200
    body = res.json()
    assert body["interpreterSource"] == "sandboxPython"
    assert body["modules"]["fastapi"] is True
    assert body["modules"]["pytest"] is True
    assert "sandboxPython" in body["configuration"]


def test_missing_module_message_omits_error_tail_and_names_all_modules() -> None:
    report = Artifact(
        id="rep-1",
        version="1",
        name="Test report",
        type="TEST_REPORT",
        created_by="agent-test",
        created_at=datetime.now(UTC),
        content={
            "format": "json",
            "report": {
                "commands": [
                    {
                        "argv": ["python", "-m", "pytest", "-q"],
                        "exitCode": 2,
                        "interpreter": "/venv/bin/python",
                        "interpreterSource": "sandboxPython",
                        "missingModules": ["fastapi", "httpx"],
                        "stdout": "ERROR tests/a.py\nERROR tests/b.py\n",
                        "stderr": "",
                    }
                ]
            },
        },
    )
    is_env, msg, summary = classify_test_env_failure_details(report, None)
    assert is_env is True
    assert "fastapi, httpx" in msg
    assert "/venv/bin/python" in msg
    assert "sandboxPython" in msg
    assert "ERROR tests/a.py" not in msg
    assert summary is not None and summary.missing_modules == ("fastapi", "httpx")
