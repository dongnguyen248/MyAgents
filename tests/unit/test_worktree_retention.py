"""Tests for 7-day branch/worktree retention and periodic cleanup (T021)."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.retention_loop import RETENTION_SWEEP_INTERVAL_SECONDS, run_retention_sweep_once
from asf.configuration.project import DEFAULT_BRANCH_RETENTION_DAYS, branch_retention_days_of
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import RunState
from asf.tools.worktree import GitWorktreeWorkspace
from asf.tools.worktree_retention import RetentionPolicy, sweep_expired

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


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


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@local")
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


def _exec(
    run_id: str,
    stage: str,
    *,
    finished_at: datetime | None = None,
    cr_state: str | None = None,
) -> WorkflowExecution:
    cr = {"id": "1", "url": "https://mr/1", "state": cr_state} if cr_state else None
    return WorkflowExecution(
        id=run_id,
        task_id="t1",
        project_id="proj",
        state=RunState(stage=stage, revisions={}),
        context={},
        definition={"id": "wf"},
        started_at=T0 - timedelta(days=10),
        updated_at=finished_at or T0,
        finished_at=finished_at,
        change_request=cr,
    )


def test_execution_finished_at_persistence_and_legacy_none() -> None:
    ex = _exec("r1", "COMPLETED", finished_at=T0)
    raw = ex.model_dump(mode="json")
    raw.pop("finished_at", None)
    legacy = WorkflowExecution.model_validate(raw)
    assert legacy.finished_at is None

    loaded = WorkflowExecution.model_validate(ex.model_dump(mode="json"))
    assert loaded.finished_at == T0


def test_branch_retention_days_defaults_to_seven() -> None:
    assert DEFAULT_BRANCH_RETENTION_DAYS == 7
    assert branch_retention_days_of({}) == 7
    assert branch_retention_days_of({"branchRetentionDays": 14}) == 14


def test_sweep_expired_respects_7_day_retention_and_protects_open_cr_and_escalated(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path)
    ws = GitWorktreeWorkspace(tmp_path / "wt")

    old = T0 - timedelta(days=8)
    recent = T0 - timedelta(days=3)

    wt_old_done = ws.ensure(repo, "proj", "run-old-done", "main")
    wt_recent = ws.ensure(repo, "proj", "run-recent", "main")
    wt_open_cr = ws.ensure(repo, "proj", "run-open-cr", "main")
    wt_closed_cr = ws.ensure(repo, "proj", "run-closed-cr", "main")
    wt_esc = ws.ensure(repo, "proj", "run-esc", "main")

    runs = {
        "run-old-done": _exec("run-old-done", "COMPLETED", finished_at=old),
        "run-recent": _exec("run-recent", "FAILED", finished_at=recent),
        "run-open-cr": _exec("run-open-cr", "COMPLETED", finished_at=old, cr_state="open"),
        "run-closed-cr": _exec("run-closed-cr", "FAILED", finished_at=old, cr_state="closed"),
        "run-esc": _exec("run-esc", "CI_ESCALATED", finished_at=old),
    }

    removed = sweep_expired(
        ws,
        projects={"proj": repo},
        execution_of=runs.get,
        policy=RetentionPolicy(now=T0, retention_days_of=lambda _pid: 7),
    )
    assert any("run-old-done" in item for item in removed)
    assert any("run-closed-cr" in item for item in removed)
    assert not wt_old_done.exists()
    assert not wt_closed_cr.exists()
    assert wt_recent.exists()
    assert wt_open_cr.exists()
    assert wt_esc.exists()


def test_periodic_retention_sweep_helper(tmp_path: Path) -> None:
    assert RETENTION_SWEEP_INTERVAL_SECONDS == 3600
    repo = _init_repo(tmp_path)
    ws = GitWorktreeWorkspace(tmp_path / "wt")
    wt_old = ws.ensure(repo, "proj", "run-expired", "main")
    ex = _exec("run-expired", "FAILED", finished_at=T0 - timedelta(days=9))
    removed = run_retention_sweep_once(
        ws,
        projects={"proj": repo},
        execution_of=lambda rid: ex if rid == "run-expired" else None,
        now=T0,
    )
    assert len(removed) == 1
    assert not wt_old.exists()


def test_project_retention_map_accepts_dict_and_repo_profiles(tmp_path: Path) -> None:
    from asf.api.retention_loop import project_retention_map

    repo_dir = tmp_path / "repo"
    dict_profiles = {
        "proj-a": {"repository": {"path": str(repo_dir), "branchRetentionDays": 14}},
        "proj-empty": {"repository": {}},
    }
    roots, days_of = project_retention_map(dict_profiles)
    assert roots == {"proj-a": repo_dir}
    assert days_of("proj-a") == 14
    assert days_of("missing") == 7

    class _RepoProfiles:
        def list_ids(self) -> list[str]:
            return ["proj-a"]

        def get(self, pid: str) -> dict | None:
            return dict_profiles.get(pid)

    roots2, days2 = project_retention_map(_RepoProfiles())
    assert roots2 == {"proj-a": repo_dir}
    assert days2("proj-a") == 14


def test_retention_sweep_via_dict_profiles_cleans_only_expired_in_tmp_path(tmp_path: Path) -> None:
    from asf.api.retention_loop import project_retention_map

    repo = _init_repo(tmp_path)
    ws = GitWorktreeWorkspace(tmp_path / "wt")
    wt_old = ws.ensure(repo, "proj", "run-old", "main")
    wt_keep = ws.ensure(repo, "proj", "run-keep", "main")
    runs = {
        "run-old": _exec("run-old", "COMPLETED", finished_at=T0 - timedelta(days=10)),
        "run-keep": _exec("run-keep", "RUNNING"),
    }
    roots, days_of = project_retention_map(
        {"proj": {"repository": {"path": str(repo), "branchRetentionDays": 7}}}
    )
    removed = sweep_expired(
        ws,
        projects=roots,
        execution_of=runs.get,
        policy=RetentionPolicy(now=T0, retention_days_of=days_of),
    )
    assert len(removed) == 1
    assert not wt_old.exists()
    assert wt_keep.exists()
