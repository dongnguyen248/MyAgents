from __future__ import annotations

import json
import os
import venv
from datetime import UTC, datetime
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from fastapi.testclient import TestClient

from asf.api.app import create_app
from asf.api.demo import DemoFactoryService, _reload_project_test_configuration
from asf.api.service import FactoryService
from asf.api.service.escalation_ops import (
    EscalationResume,
    resume_escalated_run,
    retest_escalated_run,
)
from asf.configuration.loader import load_project
from asf.contracts.models import AgentResult, Artifact, RunMetrics
from asf.orchestrator.code_loop import ESCALATED_STAGE, FIX_STEP, TEST_ESCALATED_STAGE
from asf.state_machine.machine import RunState
from asf.tools.changeset import ChangeSet
from asf.tools.local import LocalSandbox, LocalWorkspace
from asf.tools.ports import CommandSpec
from tests.unit.test_fix_diagnostics import (
    _approve_review,
    _build_orchestrator,
    _code_artifact,
    _start_run,
    _test_artifact,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _service_with(test_fn) -> tuple[FactoryService, dict]:
    orch, agents = _build_orchestrator(
        implement_fn=lambda req, _n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-implement",
            status="SUCCESS",
            output={},
            artifacts=[
                _code_artifact(
                    req,
                    artifact_id="code-1",
                    version="1",
                    changes=[{"path": "src/app.py", "operation": "create", "content": "x = 1\n"}],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        review_fn=_approve_review,
        test_fn=test_fn,
        fix_fn=lambda req, n: pytest.fail("Fix agent must not be called on ENV_FAILURE"),
    )
    return FactoryService(orch, projects={}), agents


def test_env_failure_escalates_and_retests_without_burning_fix_budget() -> None:
    def _test_fn(req, n: int) -> AgentResult:
        if n == 1:
            return AgentResult(
                request_id=req.request_id,
                agent_id="agent-test",
                status="SUCCESS",
                output={"verdict": "FAIL"},
                artifacts=[
                    _test_artifact(
                        req,
                        artifact_id="rep-1",
                        verdict="FAIL",
                        commands=[
                            {
                                "argv": ["python", "-m", "pytest", "-q"],
                                "exitCode": 2,
                                "stdout": "",
                                "stderr": "ModuleNotFoundError: No module named 'fastapi'",
                            }
                        ],
                    )
                ],
                metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
            )
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "PASS"},
            artifacts=[
                _test_artifact(
                    req,
                    artifact_id="rep-2",
                    verdict="PASS",
                    commands=[],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        )

    service, agents = _service_with(_test_fn)
    run = _start_run(service._engine)
    service.track(run.id)
    while service._engine.get(run.id).state.stage not in (TEST_ESCALATED_STAGE, "COMPLETED"):
        service._engine.tick(run.id)
    assert service._engine.get(run.id).state.stage == TEST_ESCALATED_STAGE
    assert agents["fix"].calls == 0

    client = TestClient(create_app(service))
    resp = client.post(
        f"/runs/{run.id}/escalation/retest",
        json={"reason": "installed api extra", "operator": "op"},
    )
    assert resp.status_code == 200
    while service._engine.get(run.id).state.stage != "COMPLETED":
        service._engine.tick(run.id)
    final = service._engine.get(run.id)
    assert final.state.stage == "COMPLETED"
    assert final.state.revisions.get(FIX_STEP, 0) == 0
    assert agents["fix"].calls == 0


def test_resume_on_code_fix_escalated_with_env_failure_blocks_and_suggests_retest() -> None:
    service, _ = _service_with(
        lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "PASS"},
            artifacts=[
                _test_artifact(
                    req,
                    artifact_id="rep-pass",
                    verdict="PASS",
                    commands=[],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        )
    )
    run = _start_run(service._engine)
    service.track(run.id)
    with service._engine._edit(run.id) as edited:
        edited.state = RunState(stage=ESCALATED_STAGE, revisions={FIX_STEP: 3})
        edited.artifacts["TEST_REPORT"] = Artifact(
            id="rep-env",
            type="TEST_REPORT",
            name="test-report",
            version="1",
            created_by="agent-test",
            created_at=NOW,
            content={
                "report": {
                    "verdict": "FAIL",
                    "commands": [
                        {
                            "argv": ["python", "-m", "pytest", "-q"],
                            "exitCode": 2,
                            "stdout": "",
                            "stderr": "ModuleNotFoundError: No module named 'fastapi'",
                        }
                    ],
                }
            },
        )
    with pytest.raises(ValueError, match="Fix the environment, then use Retest"):
        resume_escalated_run(service, EscalationResume(run_id=run.id, reason="try again"))

    retest_escalated_run(service, run.id, reason="env fixed", operator="op")
    assert service._engine.get(run.id).state.stage in ("TEST", "COMPLETED")


def _sandbox_test_fn(workspace: LocalWorkspace, root: Path):
    def run_test(req, n):
        token = workspace.bind("p1", None)
        try:
            sandbox = LocalSandbox(root, settings=workspace.current_sandbox_settings())
            command = CommandSpec(argv=tuple(req.context["project"]["testCommands"][0]))
            result = sandbox.run([command], ChangeSet.model_construct(changes=[]), "HEAD")
        finally:
            workspace.reset_binding(token)
        item = result.commands[0]
        verdict = "PASS" if item.exit_code == 0 else "FAIL"
        report = {
            "argv": list(command.argv),
            "exitCode": item.exit_code,
            "stdout": item.stdout,
            "stderr": item.stderr,
        }
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": verdict},
            artifacts=[
                _test_artifact(req, artifact_id=f"rep-{n}", verdict=verdict, commands=[report])
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        )

    return run_test


def _retest_service(project_file: Path, workspace: LocalWorkspace) -> DemoFactoryService:
    root = project_file.parent
    original, _ = _service_with(_sandbox_test_fn(workspace, root))
    service = DemoFactoryService(
        original._engine, projects={"p1": load_project(project_file)}, projects_dir=root
    )
    service._drive_in_background = lambda _run_id: None
    service._reload_test_configuration = lambda pid: _reload_project_test_configuration(
        service, workspace, root, pid
    )
    return service


def _tick_to(service: DemoFactoryService, run_id: str, stage: str) -> None:
    for _ in range(30):
        if service._engine.get(run_id).state.stage == stage:
            return
        service._engine.tick(run_id)
    pytest.fail(f"Run did not reach {stage}")


def test_retest_reloads_interpreter_and_commands_for_existing_run(tmp_path: Path) -> None:
    project_file = tmp_path / "p1.yaml"
    script = (
        "import sys; print(sys.executable); "
        "print(\"ModuleNotFoundError: No module named 'fastapi'\"); sys.exit(2)"
    )
    initial = ["python", "-c", script]
    profile = {
        "name": "Test",
        "repository": {"provider": "git", "path": str(tmp_path)},
        "technology": {"backend": ["python"]},
        "workflow": "software-development",
        "configuration": {"testCommands": [initial], "approval": {"mode": "human"}},
    }
    project_file.write_text(json.dumps(profile), encoding="utf-8")
    workspace = LocalWorkspace({"p1": tmp_path})
    service = _retest_service(project_file, workspace)
    run = _start_run(service._engine)
    service.track(run.id)
    with service._engine._edit(run.id) as edited:
        edited.context["project"]["testCommands"] = [initial]
    _tick_to(service, run.id, TEST_ESCALATED_STAGE)
    before = service._engine.get(run.id).artifacts["TEST_REPORT"].content["report"]
    venv_dir = tmp_path / "new-venv"
    venv.EnvBuilder(with_pip=False).create(venv_dir)
    interpreter = venv_dir / ("Scripts\\python.exe" if os.name == "nt" else "bin/python")
    assert before["commands"][0]["stdout"].splitlines()[0] != str(interpreter)
    profile["configuration"]["sandboxPython"] = str(interpreter)
    profile["configuration"]["testCommands"] = [
        ["python", "-c", "import sys; print(sys.executable)"]
    ]
    profile["configuration"]["approval"] = {"mode": "changed"}
    project_file.write_text(json.dumps(profile), encoding="utf-8")
    retest_escalated_run(service, run.id)
    _tick_to(service, run.id, "COMPLETED")
    report = service._engine.get(run.id).artifacts["TEST_REPORT"].content["report"]
    assert report["commands"][0]["stdout"].strip() == str(interpreter)
    assert service._project_profiles["p1"]["configuration"]["approval"] == {"mode": "human"}
