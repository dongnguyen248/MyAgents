from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from asf.common.constants.errors import (
    ERR_CI_FAILED,
    ERR_INTEGRATION_UNAVAILABLE,
    ERR_PROTECTED_BRANCH,
    ERR_PUSH_TARGET_FAILED,
    ERR_REMOTE_DIVERGED,
)
from asf.contracts.models import AgentMetadata, AgentRequest, AgentResult, Artifact, RunMetrics
from asf.integrations.hosting.ports import CommitCheck
from asf.orchestrator.ci_push_state import IntegrationContext, run_traceability_fields
from asf.orchestrator.engine import Orchestrator
from asf.orchestrator.registry import AgentRegistry
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.conftest import copy_fast_git_repo

pytestmark = [pytest.mark.slow, pytest.mark.git]


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_repo(tmp_path: Path) -> tuple[Path, Path, Path]:
    origin = copy_fast_git_repo(tmp_path / "origin.git", bare=True)
    repo = copy_fast_git_repo(tmp_path / "repo", branch="develop")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "init")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-u", "origin", "develop")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", "asf/task-1-id-1", str(wt), "develop")
    (wt / "feat.txt").write_text("feature\n", encoding="utf-8")
    _git(wt, "add", "feat.txt")
    _git(wt, "commit", "-m", "feat")
    return origin, repo, wt


class _Provider:
    def __init__(self, status: str = "PASS") -> None:
        self._status = status
        self.seen_shas: list[str] = []

    def commit_checks(self, *, branch: str, commit_sha: str) -> tuple[CommitCheck, ...]:
        del branch
        self.seen_shas.append(commit_sha)
        return (CommitCheck(name="ci/test", status=self._status, url="https://ci/1"),)


def _make_orchestrator(wt: Path) -> Orchestrator:
    defn = WorkflowDefinition(
        id="wf-1",
        name="Simple",
        version="1",
        steps=[
            WorkflowStepDef(
                id="TESTING",
                name="Testing",
                type="AGENT",
                stage="TESTING",
                requires_approval=False,
                agent_type="test",
                produces=["TEST_REPORT"],
            )
        ],
    )
    reg = AgentRegistry()

    class _TestAgent:
        def get_metadata(self) -> AgentMetadata:
            return AgentMetadata(
                id="tester",
                name="Tester",
                type="test",
                version="1.0.0",
                status="IDLE",
            )

        def execute(self, req: AgentRequest) -> AgentResult:
            return AgentResult(
                request_id=req.request_id,
                agent_id="tester",
                status="SUCCESS",
                output={"verdict": "PASS"},
                artifacts=[
                    Artifact(
                        id="art-1",
                        type="TEST_REPORT",
                        name="report",
                        version="1",
                        created_by="tester",
                        created_at=datetime(2026, 1, 1, tzinfo=UTC),
                        content={"verdict": "PASS", "passed": True},
                    )
                ],
                metrics=RunMetrics(duration_seconds=0.1, revision_count=0, attempt=1),
            )

    reg.register(_TestAgent())
    seq = iter(range(1, 200))
    return Orchestrator(
        defn,
        reg,
        clock=lambda: datetime(2026, 1, 1, tzinfo=UTC),
        new_id=lambda: f"id-{next(seq)}",
    )


def test_strict_order_happy_path(tmp_path: Path) -> None:
    origin, repo, wt = _init_repo(tmp_path)
    provider = _Provider(status="PASS")
    orch = _make_orchestrator(wt)
    orch.configure_integration(
        resolver=lambda _run: IntegrationContext(
            repo_path=repo,
            worktree_path=wt,
            provider=provider,
            required_checks=("ci/test",),
            ci_timeout_seconds=10,
            poll_interval_seconds=0.01,
        )
    )
    created = orch.start(
        task_id="task-1",
        project_id="proj-1",
        context={"targetBranch": "develop"},
    )
    final = orch.tick(created.id)
    assert final.state.stage == "COMPLETED"
    assert final.ci_verified_commit_sha == provider.seen_shas[-1]
    assert final.integration_steps == {
        "localTests": "PASSED",
        "pushWorkingBranch": "PASSED",
        "ciGate": "PASSED",
        "mergeTarget": "PASSED",
        "pushTarget": "PASSED",
    }
    assert _git(origin, "rev-parse", "refs/heads/develop") == final.pushed_commit_sha
    fields = run_traceability_fields(final)
    assert fields["targetBranch"] == "develop"
    assert fields["ciVerifiedCommitSha"] == final.ci_verified_commit_sha


def test_ci_failure_never_merges_target(tmp_path: Path) -> None:
    origin, repo, wt = _init_repo(tmp_path)
    base_develop = _git(repo, "rev-parse", "refs/heads/develop")
    provider = _Provider(status="FAIL")
    orch = _make_orchestrator(wt)
    orch.configure_integration(
        resolver=lambda _run: IntegrationContext(
            repo_path=repo,
            worktree_path=wt,
            provider=provider,
            required_checks=("ci/test",),
            ci_timeout_seconds=10,
            poll_interval_seconds=0.01,
        )
    )
    created = orch.start(
        task_id="task-1",
        project_id="proj-1",
        context={"targetBranch": "develop"},
    )
    final = orch.tick(created.id)
    assert final.state.stage == "FAILED"
    assert final.errors and final.errors[-1].code == ERR_CI_FAILED
    assert final.integration_steps["ciGate"] == "FAILED"
    assert _git(repo, "rev-parse", "refs/heads/develop") == base_develop
    assert _git(origin, "rev-parse", "refs/heads/develop") == base_develop


def test_target_drift_triggers_sync_retest_and_reci(tmp_path: Path) -> None:
    origin, repo, wt = _init_repo(tmp_path)
    retest_calls = 0

    class _DriftProvider:
        def __init__(self) -> None:
            self.calls = 0

        def commit_checks(self, *, branch: str, commit_sha: str) -> tuple[CommitCheck, ...]:
            del branch, commit_sha
            self.calls += 1
            if self.calls == 1:
                (repo / "drift.txt").write_text("target moved\n", encoding="utf-8")
                _git(repo, "add", "drift.txt")
                _git(repo, "commit", "-m", "target moved during CI")
                _git(repo, "push", "origin", "develop")
            return (CommitCheck(name="ci/test", status="PASS"),)

    def _retest(_run: object) -> bool:
        nonlocal retest_calls
        retest_calls += 1
        return True

    provider = _DriftProvider()
    orch = _make_orchestrator(wt)
    orch.configure_integration(
        resolver=lambda _run: IntegrationContext(
            repo_path=repo,
            worktree_path=wt,
            provider=provider,
            required_checks=("ci/test",),
            ci_timeout_seconds=10,
            poll_interval_seconds=0.01,
            retest_fn=_retest,
        )
    )
    created = orch.start(
        task_id="task-1",
        project_id="proj-1",
        context={"targetBranch": "develop"},
    )
    final = orch.tick(created.id)
    assert final.state.stage == "COMPLETED"
    assert retest_calls == 1
    assert provider.calls == 2
    assert (repo / "drift.txt").exists() and (repo / "feat.txt").exists()
    assert _git(origin, "rev-parse", "refs/heads/develop") == final.pushed_commit_sha


def test_push_target_failure_stays_failed_not_completed_with_warnings(tmp_path: Path) -> None:
    origin, repo, wt = _init_repo(tmp_path)
    hook = origin / "hooks" / "pre-receive"
    hook.write_text(
        "#!/bin/sh\nwhile read o n ref; do\n"
        '  if [ "$ref" = "refs/heads/develop" ]; then\n'
        "    echo 'protected branch rejected' >&2\n    exit 1\n  fi\ndone\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    provider = _Provider(status="PASS")
    orch = _make_orchestrator(wt)
    orch.configure_integration(
        resolver=lambda _run: IntegrationContext(
            repo_path=repo,
            worktree_path=wt,
            provider=provider,
            required_checks=("ci/test",),
            ci_timeout_seconds=10,
            poll_interval_seconds=0.01,
        )
    )
    created = orch.start(
        task_id="task-1",
        project_id="proj-1",
        context={"targetBranch": "develop"},
    )
    final = orch.tick(created.id)
    assert final.state.stage == "FAILED"
    assert final.errors and final.errors[-1].code in {
        ERR_PROTECTED_BRANCH,
        ERR_PUSH_TARGET_FAILED,
    }
    assert final.integration_steps["mergeTarget"] == "PASSED"
    assert final.integration_steps["pushTarget"] == "FAILED"
    assert final.ci_verified_commit_sha != final.pushed_commit_sha


def test_missing_resolver_fails_closed_for_target_branch_run(tmp_path: Path) -> None:
    _, _, wt = _init_repo(tmp_path)
    orch = _make_orchestrator(wt)
    created = orch.start(
        task_id="task-1",
        project_id="proj-1",
        context={"targetBranch": "develop"},
    )
    final = orch.tick(created.id)
    assert final.state.stage == "FAILED"
    assert final.errors and final.errors[-1].code == ERR_INTEGRATION_UNAVAILABLE


def test_missing_retest_callback_on_target_drift_fails_closed(tmp_path: Path) -> None:
    _, repo, wt = _init_repo(tmp_path)

    class _DriftProvider:
        def commit_checks(self, *, branch: str, commit_sha: str) -> tuple[CommitCheck, ...]:
            del branch, commit_sha
            (repo / "drift.txt").write_text("target moved\n", encoding="utf-8")
            _git(repo, "add", "drift.txt")
            _git(repo, "commit", "-m", "target moved during CI")
            _git(repo, "push", "origin", "develop")
            return (CommitCheck(name="ci/test", status="PASS"),)

    orch = _make_orchestrator(wt)
    orch.configure_integration(
        resolver=lambda _run: IntegrationContext(
            repo_path=repo,
            worktree_path=wt,
            provider=_DriftProvider(),
            required_checks=("ci/test",),
            ci_timeout_seconds=10,
            poll_interval_seconds=0.01,
            retest_fn=None,
        )
    )
    created = orch.start(
        task_id="task-1",
        project_id="proj-1",
        context={"targetBranch": "develop"},
    )
    final = orch.tick(created.id)
    assert final.state.stage == "FAILED"
    assert final.errors and final.errors[-1].code == ERR_CI_FAILED


def test_fetch_failure_during_sync_fails_closed(tmp_path: Path) -> None:
    origin, repo, wt = _init_repo(tmp_path)

    class _BreakOriginProvider:
        def commit_checks(self, *, branch: str, commit_sha: str) -> tuple[CommitCheck, ...]:
            del branch, commit_sha
            _git(wt, "remote", "set-url", "origin", str(tmp_path / "missing-origin.git"))
            return (CommitCheck(name="ci/test", status="PASS"),)

    del origin
    orch = _make_orchestrator(wt)
    orch.configure_integration(
        resolver=lambda _run: IntegrationContext(
            repo_path=repo,
            worktree_path=wt,
            provider=_BreakOriginProvider(),
            required_checks=("ci/test",),
            ci_timeout_seconds=10,
            poll_interval_seconds=0.01,
        )
    )
    created = orch.start(
        task_id="task-1",
        project_id="proj-1",
        context={"targetBranch": "develop"},
    )
    final = orch.tick(created.id)
    assert final.state.stage == "FAILED"
    assert final.errors and final.errors[-1].code == ERR_REMOTE_DIVERGED


def test_production_wiring_in_build_demo_wires_integration_and_fails_closed(
    tmp_path: Path,
) -> None:
    from asf.api.demo import build_demo

    service, engine, _ = build_demo(tmp_path, ephemeral=True)
    assert engine._integration_resolver is not None
    assert engine._teams_reporter is not None
    projects = service.list_projects()
    assert projects
    service._projects_dir = tmp_path / "projects"
    service._on_project_created = None
    empty_repo = tmp_path / "no-repo"
    empty_repo.mkdir()
    created_proj = service.create_project(
        {
            "id": "no-repo-proj",
            "name": "No Repo Project",
            "repository": {"path": str(empty_repo)},
            "technology": {"languages": ["python"]},
            "workflow": "software-development",
        }
    )
    pid = created_proj["id"]
    started = service.start_run(
        "task-prod-ref-sync",
        pid,
        inputs={"spec": {"requirement": "x"}, "implement": {"ref": "master"}},
        context={"targetBranch": "master"},
    )
    service.wait_for_drives()
    assert started.inputs["review"]["ref"] == "master"
    assert started.inputs["test"]["ref"] == "master"
    run = engine.start(
        task_id="task-prod-1",
        project_id=pid,
        context={"targetBranch": "main"},
    )
    # Force-fail closed when project has no local Git repo / hosting token
    with engine._edit(run.id) as live:
        from asf.state_machine import RunState

        ok = __import__(
            "asf.orchestrator.ci_push_state", fromlist=["maybe_run_post_test_integration"]
        ).maybe_run_post_test_integration(
            engine,
            live,
            RunState(stage="COMPLETED", revisions=live.state.revisions),
            skipped=False,
        )
    assert ok is False
    updated = engine.get(run.id)
    assert updated.state.stage == "FAILED"
    assert updated.errors and updated.errors[-1].code == ERR_INTEGRATION_UNAVAILABLE


def test_worktree_manager_uses_run_branch_name_and_supports_resume_and_retry(
    tmp_path: Path,
) -> None:
    from asf.api.demo import _WorkspaceBindingAgent
    from asf.tools.branch_integration import push_working_branch
    from asf.tools.local import LocalWorkspace
    from asf.tools.worktree import GitWorktreeWorkspace
    from asf.tools.worktree_retention import branch_for_run

    origin, repo, _ = _init_repo(tmp_path)
    worktrees = GitWorktreeWorkspace(tmp_path / "worktrees")
    workspace = LocalWorkspace({"proj-1": repo}, worktrees=worktrees)

    class _CommitStepAgent:
        def get_metadata(self) -> AgentMetadata:
            return AgentMetadata(
                id="impl",
                name="Implementer",
                type="implement",
                version="1.0.0",
                status="IDLE",
            )

        def execute(self, req: AgentRequest) -> AgentResult:
            wt_root = workspace.current_root(req.input["ref"])
            assert wt_root is not None
            (wt_root / f"{req.metadata['runId']}.txt").write_text("hi\n", encoding="utf-8")
            workspace.commit_current_worktree(f"commit {req.metadata['runId']}")
            return AgentResult(
                request_id=req.request_id,
                agent_id="impl",
                status="SUCCESS",
                output={"wt": str(wt_root)},
                metrics=RunMetrics(durationSeconds=0.01, revisionCount=1, attempt=1),
            )

    bound = _WorkspaceBindingAgent(_CommitStepAgent(), workspace, role="implement")

    run_1_id = "run-1"
    branch_1 = branch_for_run("my-task", run_1_id)
    res_1 = bound.execute(
        AgentRequest(
            request_id="req-1",
            task_id="my-task",
            project_id="proj-1",
            workflow_id="wf-1",
            agent_id="impl",
            input={"ref": "develop"},
            metadata={"runId": run_1_id, "branchName": branch_1},
        )
    )
    wt_1 = Path(res_1.output["wt"])
    assert _git(wt_1, "rev-parse", "--abbrev-ref", "HEAD") == branch_1
    pushed_1 = push_working_branch(wt_1, branch_1)
    assert _git(origin, "rev-parse", f"refs/heads/{branch_1}") == pushed_1

    # Simulate failure cleanup before resume_failed
    workspace.finish_run("proj-1", run_1_id, "FAILED")
    assert not wt_1.exists()

    # Resume reuses branch_1 with a new run_id
    run_2_id = "run-2"
    res_2 = bound.execute(
        AgentRequest(
            request_id="req-2",
            task_id="my-task",
            project_id="proj-1",
            workflow_id="wf-1",
            agent_id="impl",
            input={"ref": "develop"},
            metadata={"runId": run_2_id, "branchName": branch_1},
        )
    )
    wt_2 = Path(res_2.output["wt"])
    assert _git(wt_2, "rev-parse", "--abbrev-ref", "HEAD") == branch_1

    # Retry uses a fresh run_id and fresh branch_name
    run_3_id = "run-3"
    branch_3 = branch_for_run("my-task", run_3_id)
    assert branch_3 != branch_1
    res_3 = bound.execute(
        AgentRequest(
            request_id="req-3",
            task_id="my-task",
            project_id="proj-1",
            workflow_id="wf-1",
            agent_id="impl",
            input={"ref": "develop"},
            metadata={"runId": run_3_id, "branchName": branch_3},
        )
    )
    wt_3 = Path(res_3.output["wt"])
    assert _git(wt_3, "rev-parse", "--abbrev-ref", "HEAD") == branch_3
    pushed_3 = push_working_branch(wt_3, branch_3)
    assert _git(origin, "rev-parse", f"refs/heads/{branch_3}") == pushed_3
