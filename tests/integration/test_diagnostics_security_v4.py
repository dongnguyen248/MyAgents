"""V4 integration tests: diagnostics authz/rate-limit and allowlisted config refresh."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from uuid import uuid4

import pytest

fastapi = pytest.importorskip("fastapi", reason="requires the api extra")
from fastapi.testclient import TestClient  # noqa: E402

from asf.api.app import create_app  # noqa: E402
from asf.api.demo import (  # noqa: E402
    DemoFactoryService,
    _profile_sandbox_settings,
    _reload_project_test_configuration,
)
from asf.api.service.escalation_ops import refresh_test_configuration  # noqa: E402
from asf.approval.models import ApprovalPolicy  # noqa: E402
from asf.configuration.loader import load_projects  # noqa: E402
from asf.orchestrator.engine import Orchestrator  # noqa: E402
from asf.orchestrator.registry import AgentRegistry  # noqa: E402
from asf.storage.memory import InMemoryStore  # noqa: E402
from asf.tools.local import LocalWorkspace  # noqa: E402
from asf.workflow.loader import load_workflow  # noqa: E402

pytestmark = pytest.mark.requires_api
_ROOT = Path(__file__).resolve().parents[2]


def _write_yaml(projects_dir: Path, sandbox_py: str, repo_path: str, rule: str) -> None:
    (projects_dir / "p1.yaml").write_text(
        "id: p1\n"
        "name: P1\n"
        "technology:\n"
        "  language: python\n"
        "workflow: software-development\n"
        "repository:\n"
        f"  path: {repo_path}\n"
        "configuration:\n"
        f"  sandboxPython: {sandbox_py}\n"
        "  enabledRules:\n"
        f"    - {rule}\n"
        "  testCommands:\n"
        "    - [python, -m, pytest, -q]\n",
        encoding="utf-8",
    )


def test_diagnostics_endpoint_enforces_operator_token_and_caches_briefly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    _write_yaml(projects_dir, sys.executable, str(tmp_path), "rule-a")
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
    monkeypatch.setenv("ASF_OPERATOR_TOKEN", "op-secret-v4")
    app = create_app(service)
    client = TestClient(app)

    assert client.get("/projects/p1/sandbox/diagnostics").status_code == 401
    assert (
        client.get(
            "/projects/p1/sandbox/diagnostics",
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 403
    )
    ok1 = client.get(
        "/projects/p1/sandbox/diagnostics",
        headers={"Authorization": "Bearer op-secret-v4"},
    )
    ok2 = client.get(
        "/projects/p1/sandbox/diagnostics",
        headers={"Authorization": "Bearer op-secret-v4"},
    )
    assert ok1.status_code == 200
    assert ok2.json() == ok1.json()


def test_refresh_test_configuration_only_reloads_allowlisted_keys(tmp_path: Path) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    _write_yaml(projects_dir, "inherit", str(tmp_path), "rule-a")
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
    service = DemoFactoryService(
        engine,
        projects={"p1": {**loaded["p1"].to_contract(), "repository": {"path": str(tmp_path)}}},
        projects_dir=projects_dir,
    )
    service._reload_test_configuration = partial(
        _reload_project_test_configuration, service, workspace, projects_dir
    )
    run = service.start_run(task_id="T1", project_id="p1", inputs={"spec": {"requirement": "x"}})

    _write_yaml(projects_dir, "backend", str(tmp_path / "hijacked-repo"), "rule-hijacked")
    refresh_test_configuration(service, run)

    profile = service._project_profiles["p1"]
    assert profile["configuration"]["sandboxPython"] == "backend"
    assert profile["repository"]["path"] == str(tmp_path)
    assert profile["configuration"]["enabledRules"] == ["rule-a"]
    refreshed_events = [
        obs.event
        for obs in engine.get(run.id).observations
        if obs.event is not None and obs.event.event_type == "CONFIG_REFRESHED"
    ]
    assert len(refreshed_events) == 1
    assert refreshed_events[0].metadata["before"] == "inherit"
    assert refreshed_events[0].metadata["after"] == "backend"
