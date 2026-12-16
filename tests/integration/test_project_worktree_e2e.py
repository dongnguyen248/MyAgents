from __future__ import annotations

import subprocess
import sys
import time
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.agents.base import AgentRuntime
from asf.agents.implement import build_implement_agent
from asf.agents.test import build_test_agent
from asf.api.service import FactoryService
from asf.approval.models import ApprovalPolicy
from asf.configuration.platform import PlatformConfig
from asf.contracts.models import (
    AgentMetadata,
    AgentRequest,
    AgentResult,
    Artifact,
    RunMetrics,
    ValidationResult,
)
from asf.models.fake import ScriptedModelGateway
from asf.orchestrator import AgentRegistry, CodeLoopPolicy, Orchestrator
from asf.storage.memory import InMemoryStore
from asf.tools.fake import InMemoryRepository, ScriptedSandbox
from asf.tools.journal import JournalStore
from asf.tools.local import (
    DirectWorkspace,
    LocalWorkspace,
    ProjectWorkspaceSettings,
    SandboxSettings,
    WorkspaceRepository,
    WorkspaceSandbox,
)
from asf.tools.workspace_binding import WorkspaceBindingAgent
from asf.tools.worktree import GitWorktreeWorkspace
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.conftest import copy_fast_git_repo
from tests.integration.test_chain import make_plan_artifact, make_spec_artifact
from tests.integration.test_orchestrator_rework import TEMPLATES_DIR

pytestmark = [pytest.mark.slow, pytest.mark.git]

_NOW = datetime(2026, 3, 1, tzinfo=UTC)


class _StubArtifactAgent:
    def __init__(self, agent_type: str, artifact: Artifact) -> None:
        self._meta = AgentMetadata(
            id=f"agent-{agent_type}",
            name=agent_type,
            version="1",
            type=agent_type,
            status="IDLE",
            capabilities=[],
        )
        self._artifact = artifact

    def get_metadata(self) -> AgentMetadata:
        return self._meta

    def validate(self, request: AgentRequest) -> ValidationResult:
        del request
        return ValidationResult(valid=True, issues=[])

    def execute(self, request: AgentRequest) -> AgentResult:
        return AgentResult(
            request_id=request.request_id,
            agent_id=self._meta.id,
            status="SUCCESS",
            output={"summary": "ok"},
            artifacts=[self._artifact],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )


class _RecordingGateway(ScriptedModelGateway):
    def __init__(self, replies: list[str]) -> None:
        super().__init__(replies)
        self.requests: list[Any] = []

    def complete(self, request: Any) -> Any:
        self.requests.append(request)
        return super().complete(request)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_create_project_to_implement_reads_real_file_and_writes_worktree_only(
    tmp_path: Path,
) -> None:
    repo = copy_fast_git_repo(tmp_path / "repo", branch="main")
    target_rel = "src/greeter.py"
    (repo / "src").mkdir(parents=True, exist_ok=True)
    original_content = "def greet() -> str:\n    return 'REAL_REPO_HELLO'\n"
    (repo / target_rel).write_text(original_content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add greeter")

    worktrees = GitWorktreeWorkspace(tmp_path / "worktrees")
    workspace = LocalWorkspace(
        {},
        worktrees=worktrees,
        direct=DirectWorkspace(journals=JournalStore(tmp_path / "journals")),
    )
    repository = WorkspaceRepository(workspace, InMemoryRepository())
    sandbox = WorkspaceSandbox(workspace, ScriptedSandbox([]))

    platform = PlatformConfig.model_validate({})
    impl_reply = (
        f"FILE: {target_rel}\n"
        "<<<<<<< SEARCH\n"
        "def greet() -> str:\n"
        "    return 'REAL_REPO_HELLO'\n"
        "=======\n"
        "def greet() -> str:\n"
        "    return 'WORKTREE_UPDATED'\n"
        ">>>>>>> REPLACE\n"
    )
    gateway = _RecordingGateway([impl_reply])
    ids = count(1)
    runtime = AgentRuntime(gateway, lambda: _NOW, lambda: f"id-{next(ids)}")

    spec_art = make_spec_artifact()
    plan_art = make_plan_artifact()
    task_art = Artifact(
        id="task-1",
        type="TASK",
        name="TASK.json",
        version="1",
        content={
            "format": "json",
            "text": "Tasks",
            "tasks": [
                {
                    "id": "T1",
                    "title": "Update greeter",
                    "milestoneRef": "M1",
                    "description": "Update greet",
                    "acceptanceCriteria": ["AC1"],
                    "dependsOn": [],
                    "expectedFiles": [target_rel],
                    "verificationHint": "python -c pass",
                }
            ],
        },
        created_by="agent-task",
        created_at=_NOW,
        metadata={
            "specArtifactId": spec_art.id,
            "specVersion": spec_art.version,
            "planArtifactId": plan_art.id,
            "planVersion": plan_art.version,
        },
    )

    registry = AgentRegistry()
    registry.register(_StubArtifactAgent("spec", spec_art))
    registry.register(_StubArtifactAgent("plan", plan_art))
    registry.register(_StubArtifactAgent("task", task_art))
    impl_agent = build_implement_agent(runtime, platform, TEMPLATES_DIR, repository)
    test_agent = build_test_agent(runtime, platform, TEMPLATES_DIR, sandbox)
    registry.register(WorkspaceBindingAgent(impl_agent, workspace, role="implement"))
    registry.register(WorkspaceBindingAgent(test_agent, workspace, role="test"))

    defn = WorkflowDefinition(
        id="wf-e2e",
        name="E2E",
        version="1",
        steps=[
            WorkflowStepDef(
                id="spec",
                name="Spec",
                type="AGENT",
                stage="SPEC_DRAFT",
                agent_type="spec",
                requires_approval=False,
                produces=["SPEC"],
            ),
            WorkflowStepDef(
                id="plan",
                name="Plan",
                type="AGENT",
                stage="PLAN_DRAFT",
                agent_type="plan",
                requires_approval=False,
                consumes=["SPEC"],
                produces=["PLAN"],
            ),
            WorkflowStepDef(
                id="task",
                name="Task",
                type="AGENT",
                stage="TASK_DRAFT",
                agent_type="task",
                requires_approval=False,
                consumes=["SPEC", "PLAN"],
                produces=["TASK"],
            ),
            WorkflowStepDef(
                id="impl",
                name="Impl",
                type="AGENT",
                stage="IMPLEMENTING",
                agent_type="implement",
                requires_approval=False,
                consumes=["SPEC", "PLAN", "TASK"],
                produces=["CODE"],
            ),
            WorkflowStepDef(
                id="test",
                name="Test",
                type="AGENT",
                stage="TESTING",
                agent_type="test",
                requires_approval=False,
                consumes=["CODE", "TASK"],
                produces=["TEST_REPORT"],
            ),
        ],
    )
    orch = Orchestrator(
        definition=defn,
        registry=registry,
        store=InMemoryStore(),
        clock=lambda: _NOW,
        new_id=lambda: f"run-{next(ids)}",
        approval_policy=ApprovalPolicy(reviewers=["human"]),
        code_loop=CodeLoopPolicy(max_fixes=1),
    )

    def _on_created(profile: Any) -> None:
        workspace.set_root(profile.id, str(profile.repository["path"]))
        workspace.set_sandbox_settings(
            profile.id,
            SandboxSettings(python_executable=sys.executable),
        )
        workspace.set_workspace_settings(
            profile.id,
            ProjectWorkspaceSettings(mode="auto"),
        )

    service = FactoryService(orch, projects={}, on_project_created=_on_created)
    try:
        cmd = [
            "python",
            "-c",
            "import src.greeter as g; assert g.greet() == 'WORKTREE_UPDATED'",
        ]
        view = service.create_project(
            {
                "id": "e2e-proj",
                "name": "E2E Proj",
                "repository": {"provider": "git", "path": str(repo)},
                "technology": {"backend": ["python"]},
                "workflow": "wf-e2e",
                "configuration": {"testCommands": [cmd]},
            }
        )
        assert view["repositoryPath"] == str(repo)
        run = service.start_run(
            "task-e2e",
            "e2e-proj",
            inputs={
                "spec": {"requirement": "Update greeter"},
                "impl": {"taskItemId": "T1", "ref": "main"},
            },
            context={
                "baseRef": "main",
                "project": {"id": "e2e-proj", "name": "E2E Proj", "testCommands": [cmd]},
            },
        )
        deadline = time.monotonic() + 15.0
        final = orch.get(run.id)
        while final.state.stage not in ("COMPLETED", "FAILED", "CODE_FIX_ESCALATED"):
            assert time.monotonic() < deadline, f"Timed out at stage={final.state.stage}"
            time.sleep(0.05)
            final = orch.get(run.id)
        assert final.state.stage == "COMPLETED", (
            f"errors={[(e.code, e.message, e.details) for e in final.errors]}"
        )
        impl_reqs = [r for r in gateway.requests if r.metadata.get("agentId") == "agent-implement"]
        assert impl_reqs
        assert any("REAL_REPO_HELLO" in "\n".join(m.content for m in r.messages) for r in impl_reqs)

        wt_path = worktrees.worktree_path("e2e-proj", run.id)
        assert (
            (wt_path / target_rel)
            .read_text(encoding="utf-8")
            .strip()
            .endswith("'WORKTREE_UPDATED'")
        )
        assert (repo / target_rel).read_text(encoding="utf-8") == original_content
    finally:
        service.shutdown()
