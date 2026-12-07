from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asf.approval.models import ApprovalPolicy
from asf.common.constants.workflow import DELIVERY_MODE_DIRECT_PUSH, WORKFLOW_PROFILE_QUICK
from asf.contracts.models import AgentMetadata, AgentRequest, AgentResult, Artifact, RunMetrics
from asf.integrations.teams.report_notifier import build_teams_report_sections
from asf.orchestrator.ci_push_state import IntegrationContext
from asf.orchestrator.code_loop import CodeLoopPolicy
from asf.orchestrator.engine import Orchestrator
from asf.orchestrator.registry import AgentRegistry
from asf.storage.memory import InMemoryStore
from asf.tools.worktree import run_git
from asf.workflow.loader import load_workflow

_WF_DIR = Path(__file__).resolve().parents[2] / "workflow-definitions"


class _Stub:
    def __init__(self, aid: str, atype: str, fn: Any) -> None:
        self._meta = AgentMetadata(
            id=aid,
            name=aid,
            type=atype,
            version="1.0.0",
            status="IDLE",
            capabilities=[],
            configuration={},
        )
        self._fn = fn

    def get_metadata(self) -> AgentMetadata:
        return self._meta

    def validate(self, request: AgentRequest) -> Any:
        raise NotImplementedError

    def execute(self, request: AgentRequest) -> AgentResult:
        return self._fn(request, self._meta.id)


def _ok(req: AgentRequest, aid: str, output: dict[str, Any], arts: list[Artifact]) -> AgentResult:
    return AgentResult(
        request_id=req.request_id,
        agent_id=aid,
        status="SUCCESS",
        output=output,
        artifacts=arts,
        events=[],
        metrics=RunMetrics(duration_seconds=0.1, revision_count=0, attempt=1),
        errors=[],
    )


def _init_repo(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    bare.mkdir()
    run_git(bare, "init", "--bare", "-b", "main")
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "-b", "main")
    run_git(repo, "config", "user.email", "test@example.com")
    run_git(repo, "config", "user.name", "Test User")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    run_git(repo, "add", "app.py")
    run_git(repo, "commit", "-m", "chore: init")
    run_git(repo, "remote", "add", "origin", str(bare))
    run_git(repo, "push", "-u", "origin", "main")
    return repo, bare


def _build_direct_engine(repo: Path, *, teams_calls: list[Any]) -> Orchestrator:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    seq = iter(range(1, 200))
    new_id = lambda: f"id-{next(seq)}"  # noqa: E731

    def _impl(req: AgentRequest, aid: str) -> AgentResult:
        (repo / "app.py").write_text("x = 42\n", encoding="utf-8")
        by_type = {a.type: a for a in req.artifacts}
        meta = {
            "baseRef": req.input["ref"],
            "taskItemId": req.input["taskItemId"],
            "specArtifactId": by_type["SPEC"].id,
            "specVersion": by_type["SPEC"].version,
            "planArtifactId": by_type["PLAN"].id,
            "planVersion": by_type["PLAN"].version,
            "taskArtifactId": by_type["TASK"].id,
            "taskVersion": by_type["TASK"].version,
        }
        art = Artifact(
            id=new_id(),
            name="Code",
            type="CODE",
            version="1",
            created_by=aid,
            created_at=now,
            content={
                "changeSet": {
                    "changes": [{"path": "app.py", "operation": "modify", "content": "x = 42\n"}]
                }
            },
            metadata=meta,
        )
        return _ok(req, aid, {"summary": "updated x"}, [art])

    def _test(req: AgentRequest, aid: str) -> AgentResult:
        code = next(a for a in req.artifacts if a.type == "CODE")
        art = Artifact(
            id=new_id(),
            name="Test",
            type="TEST_REPORT",
            version="1",
            created_by=aid,
            created_at=now,
            content={"report": {"verdict": "PASS", "summary": "PASS"}},
            metadata={**code.metadata, "codeArtifactId": code.id, "codeVersion": code.version},
        )
        return _ok(req, aid, {"verdict": "PASS"}, [art])

    reg = AgentRegistry()
    reg.register(_Stub("agent-implement", "implement", _impl))
    reg.register(_Stub("agent-test", "test", _test))
    engine = Orchestrator(
        load_workflow(_WF_DIR / "software-development.yaml"),
        reg,
        clock=lambda: now,
        new_id=new_id,
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
        code_loop=CodeLoopPolicy(max_fixes=1),
    )
    from asf.orchestrator.workflow_catalog import register_workflows

    register_workflows(engine, (load_workflow(_WF_DIR / "quick-fix.yaml"),))

    def _teams(run: Any) -> bool:
        teams_calls.append(run.snapshot())
        return True

    engine.configure_integration(
        resolver=lambda _r: IntegrationContext(repo_path=repo, worktree_path=repo),
        teams_reporter=_teams,
    )
    return engine


def test_quick_direct_push_end_to_end_commits_and_pushes_to_main(tmp_path: Path) -> None:
    repo, bare = _init_repo(tmp_path)
    teams_calls: list[Any] = []
    engine = _build_direct_engine(repo, teams_calls=teams_calls)
    run = engine.start(
        task_id="direct-1",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Set x=42"}, "implement": {"ref": "main"}},
        context={
            "title": "Set x to 42",
            "workflowProfile": WORKFLOW_PROFILE_QUICK,
            "deliveryMode": DELIVERY_MODE_DIRECT_PUSH,
            "targetBranch": "main",
        },
    )
    assert run.branch_name is None
    for _ in range(5):
        if run.state.stage == "COMPLETED":
            break
        run = engine.tick(run.id)
    assert run.state.stage == "COMPLETED"
    assert run.integration_steps.get("directCommit") == "PASSED"
    assert run.integration_steps.get("directPush") == "PASSED"
    assert run.pushed_commit_sha == run_git(bare, "rev-parse", "refs/heads/main").strip()
    branches = run_git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()
    assert branches == ["main"]


def test_direct_push_failure_after_commit_retains_commit_and_alerts_teams(tmp_path: Path) -> None:
    repo, bare = _init_repo(tmp_path)
    teams_calls: list[Any] = []
    engine = _build_direct_engine(repo, teams_calls=teams_calls)
    run = engine.start(
        task_id="direct-fail",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Set x=42"}, "implement": {"ref": "main"}},
        context={
            "title": "Set x to 42",
            "workflowProfile": WORKFLOW_PROFILE_QUICK,
            "deliveryMode": DELIVERY_MODE_DIRECT_PUSH,
            "targetBranch": "main",
        },
    )
    run = engine.tick(run.id)  # implement
    # Advance origin/main while run is testing
    other = tmp_path / "other"
    run_git(tmp_path, "clone", str(bare), str(other))
    run_git(other, "config", "user.email", "other@example.com")
    run_git(other, "config", "user.name", "Other")
    (other / "remote.txt").write_text("moved\n", encoding="utf-8")
    run_git(other, "add", "remote.txt")
    run_git(other, "commit", "-m", "chore: remote advance")
    run_git(other, "push", "origin", "main")

    run = engine.tick(run.id)  # test PASS -> commit local -> push FAIL
    assert run.state.stage == "FAILED"
    assert run.integration_steps.get("directCommit") == "PASSED"
    assert run.integration_steps.get("directPush") == "FAILED"
    assert run.pushed_commit_sha == run_git(repo, "rev-parse", "HEAD").strip()
    assert len(teams_calls) == 1
    sections = build_teams_report_sections(teams_calls[0])
    assert "git pull --rebase" in sections["Risk"]
