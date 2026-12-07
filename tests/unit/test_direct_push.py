from __future__ import annotations

from pathlib import Path

import pytest

from asf.common.constants.errors import (
    ERR_DIRTY_WORKTREE,
    ERR_NO_CHANGES,
    ERR_REMOTE_DIVERGED,
    ERR_SENSITIVE_DATA_DETECTED,
    ERR_TARGET_NOT_CHECKED_OUT,
)
from asf.tools.branch_integration import BranchIntegrationError
from asf.tools.direct_push import (
    DirectPushRequest,
    direct_commit_and_push,
    direct_push_preflight,
)
from asf.tools.worktree import run_git


def _init_repo_with_origin(tmp_path: Path) -> tuple[Path, Path]:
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
    run_git(repo, "commit", "-m", "chore: initial commit")
    run_git(repo, "remote", "add", "origin", str(bare))
    run_git(repo, "push", "-u", "origin", "main")
    return repo, bare


def test_preflight_fails_closed_when_wrong_branch_checked_out(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_origin(tmp_path)
    run_git(repo, "checkout", "-b", "other-branch")
    with pytest.raises(BranchIntegrationError) as exc:
        direct_push_preflight(repo, "main")
    assert exc.value.code == ERR_TARGET_NOT_CHECKED_OUT
    assert "other-branch" in exc.value.message
    assert run_git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == "other-branch"


def test_preflight_fails_closed_when_working_tree_dirty(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_origin(tmp_path)
    (repo / "wip.txt").write_text("developer wip\n", encoding="utf-8")
    with pytest.raises(BranchIntegrationError) as exc:
        direct_push_preflight(repo, "main")
    assert exc.value.code == ERR_DIRTY_WORKTREE


def test_direct_commit_and_push_stages_only_exact_changeset_paths(tmp_path: Path) -> None:
    repo, bare = _init_repo_with_origin(tmp_path)
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "untracked_cache.tmp").write_text("temp\n", encoding="utf-8")
    result = direct_commit_and_push(
        DirectPushRequest(
            repo_path=repo,
            target_branch="main",
            changed_paths=("app.py",),
            commit_message="fix(app): update x",
        )
    )
    assert result.pushed is True
    assert result.staged_paths == ("app.py",)
    committed_files = run_git(repo, "show", "--name-only", "--pretty=format:", result.commit_sha)
    assert committed_files.strip().splitlines() == ["app.py"]
    assert run_git(bare, "rev-parse", "refs/heads/main").strip() == result.commit_sha
    branches = run_git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()
    assert branches == ["main"]


def test_direct_commit_and_push_refuses_empty_changeset(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_origin(tmp_path)
    with pytest.raises(BranchIntegrationError) as exc:
        direct_commit_and_push(
            DirectPushRequest(
                repo_path=repo,
                target_branch="main",
                changed_paths=(),
                commit_message="fix: empty",
            )
        )
    assert exc.value.code == ERR_NO_CHANGES


def test_direct_commit_and_push_blocks_secrets_before_commit(tmp_path: Path) -> None:
    repo, _ = _init_repo_with_origin(tmp_path)
    fake_secret = (
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END RSA PRIVATE KEY-----\n"
    )
    (repo / "app.py").write_text(fake_secret, encoding="utf-8")
    before_sha = run_git(repo, "rev-parse", "HEAD").strip()
    with pytest.raises(BranchIntegrationError) as exc:
        direct_commit_and_push(
            DirectPushRequest(
                repo_path=repo,
                target_branch="main",
                changed_paths=("app.py",),
                commit_message="fix: add key",
            )
        )
    assert exc.value.code == ERR_SENSITIVE_DATA_DETECTED
    assert run_git(repo, "rev-parse", "HEAD").strip() == before_sha


def test_direct_commit_retains_local_commit_when_remote_diverged(tmp_path: Path) -> None:
    repo, bare = _init_repo_with_origin(tmp_path)
    other = tmp_path / "other"
    run_git(tmp_path, "clone", str(bare), str(other))
    run_git(other, "config", "user.email", "other@example.com")
    run_git(other, "config", "user.name", "Other")
    (other / "other.txt").write_text("remote move\n", encoding="utf-8")
    run_git(other, "add", "other.txt")
    run_git(other, "commit", "-m", "chore: remote commit")
    run_git(other, "push", "origin", "main")

    (repo / "app.py").write_text("x = 99\n", encoding="utf-8")
    with pytest.raises(BranchIntegrationError) as exc:
        direct_commit_and_push(
            DirectPushRequest(
                repo_path=repo,
                target_branch="main",
                changed_paths=("app.py",),
                commit_message="fix: local update",
            )
        )
    assert exc.value.code == ERR_REMOTE_DIVERGED
    assert exc.value.local_merged is True
    assert exc.value.pushed_commit_sha is not None
    assert run_git(repo, "rev-parse", "HEAD").strip() == exc.value.pushed_commit_sha
