"""Tests for sequential per-item push (worktree push_branch & ChangeSet API) (T014, T015)."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from asf.contracts.models import AgentRequest, Artifact
from asf.integrations.hosting.actions import build_hosting_actions
from asf.integrations.hosting.gitlab import GitLabProvider
from asf.integrations.hosting.ports import ChangeRequestRef, PipelineRef, PushResult
from asf.orchestrator.ci_push_state import ci_push_metadata
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import RunState
from asf.tools.worktree import GitWorktreeWorkspace
from asf.workflow.definition import WorkflowStepDef

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
PROFILES = {"proj": {"repository": {"provider": "gitlab", "url": "https://gitlab.com/g/proj"}}}


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(  # noqa: S603, S607
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"git {args} failed: {proc.stderr or proc.stdout}")
    return proc.stdout.strip()


def _init_repo_with_bare_remote(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "remote.git"
    bare.mkdir()
    _git(bare, "init", "--bare")
    repo = tmp_path / "primary"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@local")
    (repo / "keep.txt").write_text("base\n", encoding="utf-8")
    (repo / "delete_me.txt").write_text("bye\n", encoding="utf-8")
    (repo / "rename_me.txt").write_text("move\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-u", "origin", "main")
    return repo, bare


def test_worktree_isolation_sequential_commits_and_concurrent_runs(tmp_path: Path) -> None:
    repo, bare = _init_repo_with_bare_remote(tmp_path)
    # Uncommitted edits on primary checkout must stay untouched (SC-001)
    (repo / "keep.txt").write_text("local-uncommitted-edit\n", encoding="utf-8")
    (repo / "untracked.txt").write_text("scratch\n", encoding="utf-8")
    before_status = _git(repo, "status", "--porcelain")

    ws = GitWorktreeWorkspace(tmp_path / "worktrees")
    wt1 = ws.ensure(repo, "proj", "run-1", "main")
    wt2 = ws.ensure(repo, "proj", "run-2", "main")

    # 3 sequential commits on wt1: modify, delete, rename (SC-002)
    (wt1 / "keep.txt").write_text("v1\n", encoding="utf-8")
    ws.commit_all(wt1, "item T1: modify keep.txt")
    (wt1 / "delete_me.txt").unlink()
    ws.commit_all(wt1, "item T2: delete delete_me.txt")
    (wt1 / "rename_me.txt").rename(wt1 / "renamed.txt")
    ws.commit_all(wt1, "item T3: rename rename_me.txt")

    # Concurrent run-2 stays isolated (SC-003)
    (wt2 / "other.txt").write_text("run2\n", encoding="utf-8")
    ws.commit_all(wt2, "run2 commit")
    assert not (wt1 / "other.txt").exists()
    assert not (wt2 / "renamed.txt").exists()

    # Push wt1 to bare remote and verify sequential commits landed cleanly
    _git(wt1, "push", str(bare), "HEAD:refs/heads/asf/task-1-run-1")
    head_sha = _git(bare, "rev-parse", "asf/task-1-run-1").strip()
    assert len(head_sha) == 40
    log = _git(bare, "log", "--oneline", "asf/task-1-run-1")
    assert "item T1: modify keep.txt" in log
    assert "item T2: delete delete_me.txt" in log
    assert "item T3: rename rename_me.txt" in log
    assert "run2 commit" not in log
    assert _git(repo, "status", "--porcelain") == before_status


def test_gitlab_and_github_expose_push_branch_method(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import asf.integrations.hosting.github as gh_mod
    import asf.integrations.hosting.gitlab as gl_mod
    from asf.integrations.hosting.github import GitHubProvider

    calls: list[tuple[Path, str]] = []

    def _fake_push(
        *, worktree: Path, remote_url: str, branch: str, token: str | None
    ) -> PushResult:
        calls.append((worktree, branch))
        return PushResult(branch=branch, commit_sha="b" * 40)

    monkeypatch.setattr(gl_mod, "push_branch", _fake_push)
    monkeypatch.setattr(gh_mod, "push_branch", _fake_push)
    gl = GitLabProvider(
        api_base="https://gitlab.example.com/api/v4", project_path="g/proj", token="tok"
    )
    gh = GitHubProvider(api_base="https://api.github.com", owner="org", repo="app", token="tok")
    r1 = gl.push_branch(worktree=tmp_path, branch="asf/b1", base_branch="main")
    r2 = gh.push_branch(worktree=tmp_path, branch="asf/b2", base_branch="main")
    assert r1.commit_sha == "b" * 40
    assert r2.commit_sha == "b" * 40
    assert calls == [(tmp_path, "asf/b1"), (tmp_path, "asf/b2")]


def test_zero_change_run_skips_push_and_cr(monkeypatch: pytest.MonkeyPatch) -> None:
    import asf.integrations.hosting.provider_source as ps

    calls: list[str] = []

    class _Provider:
        def push_changeset(self, **kw: Any) -> PushResult:
            calls.append("push")
            return PushResult(branch=kw["branch"], commit_sha="a" * 40)

        def remote_branch_head(self, *, branch: str) -> str | None:
            return None

        def open_change_request(self, **kw: Any) -> ChangeRequestRef:
            calls.append("open")
            return ChangeRequestRef("1", "https://mr/1", "open", kw["branch"])

        def pipeline_status(self, **kw: Any) -> PipelineRef | None:
            calls.append("pipeline")
            return None

    monkeypatch.setattr(ps, "build_provider", lambda *a, **kw: _Provider())
    actions = build_hosting_actions(profiles=lambda pid: PROFILES.get(pid), clock=lambda: T0)
    req = AgentRequest(
        request_id="req-1",
        task_id="t1",
        project_id="proj",
        workflow_id="wf",
        agent_id="action:run-pipeline",
        artifacts=[
            Artifact(
                id="c1",
                type="CODE",
                name="CODE.json",
                version="1",
                content={"format": "json", "changeSet": {"changes": []}},
                created_by="agent-implement",
                created_at=T0,
                metadata={"baseRef": "main"},
            )
        ],
        metadata={"attempt": 1, "runId": "r1", "stepId": "ci"},
    )
    res = actions["run-pipeline"](req)
    assert res.status == "SUCCESS"
    assert res.output["skipped"] is True
    assert calls == []


def test_multi_item_sequential_push_changeset_deduplicates_code_artifact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asf.integrations.hosting.provider_source as ps

    pushed_messages: list[str] = []
    head_sha: str | None = None

    class _Provider:
        def push_changeset(self, **kw: Any) -> PushResult:
            nonlocal head_sha
            pushed_messages.append(kw["message"])
            head_sha = chr(ord("a") + len(pushed_messages) - 1) * 40
            return PushResult(branch=kw["branch"], commit_sha=head_sha)

        def remote_branch_head(self, *, branch: str) -> str | None:
            return head_sha

        def open_change_request(self, **kw: Any) -> ChangeRequestRef:
            return ChangeRequestRef("1", "https://mr/1", "open", kw["branch"])

        def pipeline_status(self, **kw: Any) -> PipelineRef:
            return PipelineRef("1", "PASS", "https://ci/1")

    def _art(item_id: str, path: str) -> Artifact:
        return Artifact(
            id=f"art-{item_id}",
            type="CODE",
            name="CODE.json",
            version="1",
            content={
                "format": "json",
                "changeSet": {
                    "changes": [{"path": path, "operation": "create", "content": f"{item_id}\n"}]
                },
            },
            created_by="agent-implement",
            created_at=T0,
            metadata={"baseRef": "main"},
        )

    a1, a2, a3 = _art("T1", "f1.py"), _art("T2", "f2.py"), _art("T3", "f1.py")
    run = WorkflowExecution(
        id="r1",
        task_id="task-1",
        project_id="proj",
        state=RunState(stage="CI", revisions={}),
        context={"title": "Multi"},
        definition={"id": "wf"},
        started_at=T0,
        updated_at=T0,
        task_order=["T1", "T2", "T3"],
        item_results={"T1": {"CODE": a1}, "T2": {"CODE": a2}, "T3": {"CODE": a3}},
        artifacts={"CODE": a3},
    )
    step = WorkflowStepDef(
        id="ci",
        name="CI",
        type="INTEGRATION",
        stage="CI",
        action="run-pipeline",
        requires_approval=False,
    )
    meta = ci_push_metadata(run, step, 1)
    assert len(meta["itemChanges"]) == 3

    monkeypatch.setattr(ps, "build_provider", lambda *a, **kw: _Provider())
    actions = build_hosting_actions(profiles=lambda pid: PROFILES.get(pid), clock=lambda: T0)
    res = actions["run-pipeline"](
        AgentRequest(
            request_id="req-1",
            task_id="task-1",
            project_id="proj",
            workflow_id="wf",
            agent_id="action:run-pipeline",
            artifacts=[a3],
            metadata=meta,
        )
    )
    assert res.status == "SUCCESS"
    assert len(pushed_messages) == 3
    assert res.output["commit"] == "c" * 40
