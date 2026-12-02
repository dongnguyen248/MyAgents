from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from asf.common.constants.errors import (
    ERR_CI_FAILED,
    ERR_DIRTY_WORKTREE,
    ERR_MERGE_CONFLICT,
    ERR_PROTECTED_BRANCH,
    ERR_PUSH_TARGET_FAILED,
    ERR_PUSH_WORKING_BRANCH_FAILED,
    ERR_REMOTE_DIVERGED,
    ERR_TARGET_NOT_CHECKED_OUT,
)
from asf.tools.branch_integration import (
    BranchIntegrationError,
    MergePushRequest,
    merge_and_push_target,
    push_working_branch,
    sync_working_branch_with_target,
)


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_repo_with_origin(tmp_path: Path) -> tuple[Path, Path, Path]:
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "develop")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / "app.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "app.txt")
    _git(repo, "commit", "-m", "init")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-u", "origin", "develop")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", "asf/task-1", str(wt), "develop")
    return origin, repo, wt


def test_push_working_branch_and_merge_to_target(tmp_path: Path) -> None:
    origin, repo, wt = _init_repo_with_origin(tmp_path)
    (wt / "feat.txt").write_text("hello\n", encoding="utf-8")
    _git(wt, "add", "feat.txt")
    _git(wt, "commit", "-m", "add feat")

    pushed_sha = push_working_branch(wt, "asf/task-1")
    assert _git(origin, "rev-parse", "refs/heads/asf/task-1") == pushed_sha

    merge_sha = merge_and_push_target(
        MergePushRequest(
            repo_path=repo,
            worktree_path=wt,
            working_branch="asf/task-1",
            target_branch="develop",
            verified_commit_sha=pushed_sha,
        )
    )
    assert _git(origin, "rev-parse", "refs/heads/develop") == merge_sha
    assert (repo / "feat.txt").read_text(encoding="utf-8") == "hello\n"


def test_push_working_branch_fails_without_origin(tmp_path: Path) -> None:
    repo = tmp_path / "local"
    repo.mkdir()
    _git(repo, "init", "-b", "develop")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "init")

    with pytest.raises(BranchIntegrationError) as exc:
        push_working_branch(repo, "develop")
    assert exc.value.code == ERR_PUSH_WORKING_BRANCH_FAILED


def test_sync_working_branch_with_target_detects_drift_and_merges(tmp_path: Path) -> None:
    _, repo, wt = _init_repo_with_origin(tmp_path)
    assert sync_working_branch_with_target(repo, wt, "asf/task-1", "develop") is False

    (repo / "other.txt").write_text("from target\n", encoding="utf-8")
    _git(repo, "add", "other.txt")
    _git(repo, "commit", "-m", "target moved")

    assert sync_working_branch_with_target(repo, wt, "asf/task-1", "develop") is True
    assert (wt / "other.txt").read_text(encoding="utf-8") == "from target\n"


def test_merge_and_push_target_rejects_dirty_tree_and_sha_mismatch(tmp_path: Path) -> None:
    _, repo, wt = _init_repo_with_origin(tmp_path)
    (wt / "feat.txt").write_text("hello\n", encoding="utf-8")
    _git(wt, "add", "feat.txt")
    _git(wt, "commit", "-m", "add feat")
    sha = _git(wt, "rev-parse", "HEAD")

    with pytest.raises(BranchIntegrationError) as mismatch:
        merge_and_push_target(MergePushRequest(repo, wt, "asf/task-1", "develop", "0" * 40))
    assert mismatch.value.code == ERR_CI_FAILED

    (repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    with pytest.raises(BranchIntegrationError) as dirty:
        merge_and_push_target(MergePushRequest(repo, wt, "asf/task-1", "develop", sha))
    assert dirty.value.code == ERR_DIRTY_WORKTREE


def test_merge_conflict_aborts_cleanly(tmp_path: Path) -> None:
    _, repo, wt = _init_repo_with_origin(tmp_path)
    (repo / "app.txt").write_text("target change\n", encoding="utf-8")
    _git(repo, "add", "app.txt")
    _git(repo, "commit", "-m", "target change")

    (wt / "app.txt").write_text("task change\n", encoding="utf-8")
    _git(wt, "add", "app.txt")
    _git(wt, "commit", "-m", "task change")
    sha = _git(wt, "rev-parse", "HEAD")

    with pytest.raises(BranchIntegrationError) as exc:
        merge_and_push_target(MergePushRequest(repo, wt, "asf/task-1", "develop", sha))
    assert exc.value.code == ERR_MERGE_CONFLICT
    assert _git(repo, "status", "--porcelain") == ""


def test_remote_divergence_blocks_merge(tmp_path: Path) -> None:
    origin, repo, wt = _init_repo_with_origin(tmp_path)
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-b", "develop", str(origin), str(other))
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "Other")
    (other / "remote.txt").write_text("ahead\n", encoding="utf-8")
    _git(other, "add", "remote.txt")
    _git(other, "commit", "-m", "remote ahead")
    _git(other, "push", "origin", "develop")

    (wt / "feat.txt").write_text("feat\n", encoding="utf-8")
    _git(wt, "add", "feat.txt")
    _git(wt, "commit", "-m", "feat")
    sha = _git(wt, "rev-parse", "HEAD")

    with pytest.raises(BranchIntegrationError) as exc:
        merge_and_push_target(MergePushRequest(repo, wt, "asf/task-1", "develop", sha))
    assert exc.value.code == ERR_REMOTE_DIVERGED


def test_push_failure_preserves_local_merge_commit(tmp_path: Path) -> None:
    origin, repo, wt = _init_repo_with_origin(tmp_path)
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'protected branch rejected' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)

    (wt / "feat.txt").write_text("feat\n", encoding="utf-8")
    _git(wt, "add", "feat.txt")
    _git(wt, "commit", "-m", "feat")
    sha = _git(wt, "rev-parse", "HEAD")

    with pytest.raises(BranchIntegrationError) as exc:
        merge_and_push_target(MergePushRequest(repo, wt, "asf/task-1", "develop", sha))
    assert exc.value.code in {ERR_PROTECTED_BRANCH, ERR_PUSH_TARGET_FAILED}
    assert exc.value.local_merged is True
    assert exc.value.pushed_commit_sha == _git(repo, "rev-parse", "refs/heads/develop")


def test_concurrent_runs_different_targets_serialize_on_shared_repo(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    origin, repo, wt1 = _init_repo_with_origin(tmp_path)
    _git(repo, "branch", "release", "develop")
    _git(repo, "push", "origin", "release")
    wt2 = tmp_path / "wt2"
    _git(repo, "worktree", "add", "-b", "asf/task-2", str(wt2), "release")

    (wt1 / "f1.txt").write_text("one\n", encoding="utf-8")
    _git(wt1, "add", "f1.txt")
    _git(wt1, "commit", "-m", "f1")
    sha1 = push_working_branch(wt1, "asf/task-1")

    (wt2 / "f2.txt").write_text("two\n", encoding="utf-8")
    _git(wt2, "add", "f2.txt")
    _git(wt2, "commit", "-m", "f2")
    sha2 = push_working_branch(wt2, "asf/task-2")

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut1 = pool.submit(
            merge_and_push_target,
            MergePushRequest(repo, wt1, "asf/task-1", "develop", sha1),
        )
        fut2 = pool.submit(
            merge_and_push_target,
            MergePushRequest(repo, wt2, "asf/task-2", "release", sha2),
        )
        m1 = fut1.result()
        m2 = fut2.result()

    assert _git(origin, "rev-parse", "refs/heads/develop") == m1
    assert _git(origin, "rev-parse", "refs/heads/release") == m2
    assert _git(repo, "status", "--porcelain") == ""


def test_merge_fails_closed_when_main_worktree_is_dirty(tmp_path: Path) -> None:
    _, repo, wt = _init_repo_with_origin(tmp_path)
    (wt / "feat.txt").write_text("feat\n", encoding="utf-8")
    _git(wt, "add", "feat.txt")
    _git(wt, "commit", "-m", "feat")
    sha = push_working_branch(wt, "asf/task-1")
    (repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    with pytest.raises(BranchIntegrationError) as exc:
        merge_and_push_target(
            MergePushRequest(
                repo, wt, "asf/task-1", "develop", sha, require_target_checked_out=True
            )
        )
    assert exc.value.code == ERR_DIRTY_WORKTREE


def test_merge_fails_closed_when_main_repo_on_different_branch(tmp_path: Path) -> None:
    _, repo, wt = _init_repo_with_origin(tmp_path)
    (wt / "feat.txt").write_text("feat\n", encoding="utf-8")
    _git(wt, "add", "feat.txt")
    _git(wt, "commit", "-m", "feat")
    sha = push_working_branch(wt, "asf/task-1")
    _git(repo, "checkout", "-b", "feature/in-progress")
    with pytest.raises(BranchIntegrationError) as exc:
        merge_and_push_target(
            MergePushRequest(
                repo, wt, "asf/task-1", "develop", sha, require_target_checked_out=True
            )
        )
    assert exc.value.code == ERR_TARGET_NOT_CHECKED_OUT
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "feature/in-progress"
