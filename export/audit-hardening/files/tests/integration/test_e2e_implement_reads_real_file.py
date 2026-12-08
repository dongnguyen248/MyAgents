"""End-to-end: a real git project, a real file read, a change in the worktree.

The chain under test is the one F-12 touches: a project is registered through
the dashboard API with a real folder on disk, the code loop runs against it with
a scripted model, ``ImplementAgent`` reads an existing file to build its prompt,
and the resulting change set is applied to the *run's worktree* — the project
folder itself is never modified.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any

import pytest
import yaml

from asf.agents.base import AgentRuntime
from asf.agents.implement import build_implement_agent
from asf.agents.plan import build_plan_agent
from asf.agents.review import build_review_agent
from asf.agents.spec import build_spec_agent
from asf.agents.task import build_task_agent
from asf.agents.test import build_test_agent
from asf.agents.test.agent import CommandResult, SandboxResult
from asf.api.service import FactoryService
from asf.approval.models import ApprovalPolicy
from asf.models.fake import ScriptedModelGateway
from asf.orchestrator import AgentRegistry, CodeLoopPolicy, Orchestrator
from asf.storage.memory import InMemoryStore
from asf.tools.fake import InMemoryRepository
from asf.tools.local import LocalWorkspace, WorkspaceRepository, WorkspaceSandbox
from asf.tools.workspace_binding import WorkspaceBindingAgent as _WorkspaceBindingAgent
from asf.tools.worktree import GitWorktreeWorkspace
from asf.workflow.definition import WorkflowDefinition
from tests.conftest import copy_fast_git_repo
from tests.integration.test_chain import (
    make_plan_artifact,
    make_spec_artifact,
    make_task_artifact,
)
from tests.integration.test_orchestrator_rework import (
    PLATFORM,
    TEMPLATES_DIR,
    change,
    drive,
    review,
)

pytestmark = [pytest.mark.slow, pytest.mark.git]

ORIGINAL = "def add(a, b):\n    return a - b\n"
IMPLEMENTED = "def add(a, b):\n    return a + b\n"
# Proves the change set landed *and* runs: it only passes in the worktree.
VERIFY = "import calculator; assert calculator.add(1, 2) == 3"


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_git_repo(tmp_path: Path) -> Path:
    repo = copy_fast_git_repo(tmp_path / "repo", branch="main")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    (repo / "calculator.py").write_text(ORIGINAL, encoding="utf-8")
    _git(repo, "add", "README.md", "calculator.py")
    _git(repo, "commit", "-m", "init")
    return repo


class _AlwaysPassSandbox:
    """Fallback sandbox: never used once a workspace root is bound."""

    def run(
        self, commands: Any, changes: Any, ref: str, *, fail_fast: bool = True
    ) -> SandboxResult:
        del changes, ref, fail_fast
        return SandboxResult(tuple(CommandResult(0, "", "", 1) for _ in commands))


def _build(
    tmp_path: Path, repo: Path
) -> tuple[FactoryService, Orchestrator, LocalWorkspace, dict[str, ScriptedModelGateway]]:
    worktrees = GitWorktreeWorkspace(tmp_path / "worktrees")
    workspace = LocalWorkspace({"p1": repo}, worktrees=worktrees)
    repository = WorkspaceRepository(workspace, InMemoryRepository())
    sandbox = WorkspaceSandbox(workspace, _AlwaysPassSandbox())

    ids = count(1)
    gateways: dict[str, ScriptedModelGateway] = {}

    def rt(name: str, replies: list[str]) -> AgentRuntime:
        gateway = ScriptedModelGateway(replies)
        gateways[name] = gateway
        return AgentRuntime(
            gateway,
            lambda: datetime(2026, 11, 2, 0, 0, tzinfo=UTC),
            lambda: f"{name}-{next(ids)}",
        )

    registry = AgentRegistry()
    registry.register(
        build_spec_agent(
            rt("spec", [make_spec_artifact().content["text"]]), PLATFORM, TEMPLATES_DIR
        )
    )
    registry.register(
        build_plan_agent(
            rt("plan", [make_plan_artifact().content["text"]]), PLATFORM, TEMPLATES_DIR
        )
    )
    task_payload = json.loads(make_task_artifact().content["text"])
    task_payload["tasks"][0]["expectedFiles"] = ["calculator.py"]
    registry.register(
        build_task_agent(rt("task", [json.dumps(task_payload)]), PLATFORM, TEMPLATES_DIR)
    )
    implement = build_implement_agent(
        rt("implement", [change("calculator.py", IMPLEMENTED)]),
        PLATFORM,
        TEMPLATES_DIR,
        repository,
    )
    registry.register(_WorkspaceBindingAgent(implement, workspace, role="implement"))
    registry.register(build_review_agent(rt("review", [review()]), PLATFORM, TEMPLATES_DIR))
    test = build_test_agent(rt("test", []), PLATFORM, TEMPLATES_DIR, sandbox)
    registry.register(_WorkspaceBindingAgent(test, workspace, role="test"))

    definition = WorkflowDefinition.model_validate(
        yaml.safe_load(
            (
                Path(__file__).resolve().parents[2]
                / "workflow-definitions"
                / "software-development.yaml"
            ).read_text(encoding="utf-8")
        )
    )
    definition = definition.model_copy(update={"steps": definition.steps[:6]})
    store = InMemoryStore()
    orchestrator = Orchestrator(
        definition,
        registry,
        clock=lambda: datetime(2026, 11, 2, 0, 0, tzinfo=UTC),
        new_id=lambda: f"orch-{next(ids)}",
        store=store,
        approval_policy=ApprovalPolicy(reviewers=["reviewer", "op"]),
        code_loop=CodeLoopPolicy(max_fixes=2, all_task_items=False),
    )
    service = FactoryService(
        orchestrator,
        projects={},
        store=store,
        clock=lambda: datetime(2026, 11, 2, 0, 0, tzinfo=UTC),
    )
    return service, orchestrator, workspace, gateways


def test_implement_reads_a_real_file_and_changes_only_the_run_worktree(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path)
    head_before = _git(repo, "rev-parse", "main")
    service, orchestrator, _workspace, gateways = _build(tmp_path, repo)

    created = service.create_project(
        {
            "id": "p1",
            "name": "Calc",
            "repository": {"provider": "github", "path": str(repo)},
            "technology": {"backend": ["python"], "frontend": []},
            "workflow": "software-development",
        }
    )
    assert created["repositoryPath"] == str(repo)

    run = orchestrator.start(
        task_id="t1",
        project_id="p1",
        inputs={
            "spec": {"requirement": "calculator"},
            "implement": {"taskItemId": "T1", "ref": "main"},
            "review": {"taskItemId": "T1", "ref": "main"},
            "test": {"taskItemId": "T1", "ref": "main"},
        },
        context={"project": {"testCommands": [[sys.executable, "-c", VERIFY]]}},
    )
    final = drive(orchestrator, run)

    assert final.state.stage == "COMPLETED"
    # The implement prompt carried the file as it exists on disk: a real read.
    prompts = "\n".join(
        message.content
        for request in gateways["implement"].requests
        for message in request.messages
    )
    assert "<<<FILE: calculator.py>>>" in prompts
    assert "return a - b" in prompts

    # The change set landed in the run's own worktree, and the test step ran
    # there against the changed code (VERIFY would fail on the original).
    worktree = tmp_path / "worktrees" / "p1" / final.id
    assert worktree.is_dir()
    assert (worktree / "calculator.py").read_text(encoding="utf-8") == IMPLEMENTED

    # The project folder the operator pointed at was not touched at all.
    assert (repo / "calculator.py").read_text(encoding="utf-8") == ORIGINAL
    assert _git(repo, "rev-parse", "main") == head_before
    assert _git(repo, "status", "--porcelain") == ""
