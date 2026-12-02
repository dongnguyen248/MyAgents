"""R7 tests: technology -> testCommands, NO_TEST_COMMANDS escalation, and stackRoots."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.demo import DemoFactoryService
from asf.approval.models import ApprovalPolicy
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.env_failure import _is_cross_stack_unrelated
from asf.orchestrator.preflight_port import PreflightRequest, SandboxProviderPreflight
from asf.storage.memory import InMemoryStore
from asf.tools.ports import SandboxResult
from asf.workflow.loader import load_workflow

_ROOT = Path(__file__).resolve().parents[2]


class _DummySandbox:
    def run(self, commands, changes, ref, *, fail_fast=True) -> SandboxResult:  # noqa: ARG002
        return SandboxResult(commands=())


def _service_for_technologies(techs: list[str]) -> DemoFactoryService:
    defn = load_workflow(_ROOT / "workflow-definitions" / "software-development.yaml")
    engine = Orchestrator(
        defn,
        AgentRegistry(),
        clock=lambda: datetime.now(UTC),
        new_id=lambda: str(uuid4()),
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
    )
    return DemoFactoryService(
        engine,
        projects={
            "p1": {
                "id": "p1",
                "name": "P1",
                "technologies": techs,
                "workflow": "software-development",
                "status": "ACTIVE",
            }
        },
        projects_dir=_ROOT / "projects",
    )


def test_technology_to_test_commands_mapping_and_unknown_never_falls_back_to_pytest() -> None:
    assert _service_for_technologies(["python"])._default_test_commands("p1") == [
        ["python", "-m", "pytest", "-q"]
    ]
    assert _service_for_technologies(["maven"])._default_test_commands("p1") == [["mvn", "test"]]
    assert _service_for_technologies(["gradle"])._default_test_commands("p1") == [
        ["gradle", "test"]
    ]
    assert _service_for_technologies(["typescript"])._default_test_commands("p1") == [
        ["npm", "test"]
    ]
    assert _service_for_technologies(["vitest"])._default_test_commands("p1") == [
        ["npx", "vitest", "run"]
    ]
    assert _service_for_technologies(["jest"])._default_test_commands("p1") == [["npx", "jest"]]
    assert _service_for_technologies(["python", "typescript"])._default_test_commands("p1") == [
        ["python", "-m", "pytest", "-q"]
    ]
    assert _service_for_technologies(["rust"])._default_test_commands("p1") == []


def test_empty_test_commands_triggers_no_test_commands_preflight_escalation() -> None:
    preflight = SandboxProviderPreflight(sandbox=_DummySandbox())
    res = preflight.check(
        PreflightRequest(
            run_id="r1",
            project_id="p1",
            project_profile={},
            test_commands=[],
        )
    )
    assert res.ok is False
    assert res.reason == "NO_TEST_COMMANDS"
    assert res.suggested_actions


def test_cross_stack_unrelated_recognizes_apps_dashboard_edits_with_stack_roots() -> None:
    pytest_out = (
        "ERROR tests/unit/test_api_app.py\nModuleNotFoundError: No module named 'fastapi'\n"
    )
    changed = ["apps/dashboard/src/components/workflows/TestStopPanel.tsx"]
    assert _is_cross_stack_unrelated(pytest_out, changed, ("apps/dashboard/",)) is True
    assert (
        _is_cross_stack_unrelated(pytest_out, ["src/asf/api/app.py"], ("apps/dashboard/",)) is False
    )
