"""Tests for local Git branch discovery and safe branch validation (T008)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from asf.tools.branch_integration import (
    is_safe_branch_name,
    list_project_branches,
    verify_local_branch_exists,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(  # noqa: S603, S607
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"git {args} failed: {proc.stderr or proc.stdout}")
    return proc.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-b", "master")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "test@local")
    (path / "README.md").write_text("hi\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "init")
    return path


def test_list_branches_with_packed_refs_and_active_branch(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _git(repo, "branch", "feature-x")
    _git(repo, "pack-refs", "--all")

    summary = list_project_branches("proj", repo)
    assert summary == {
        "projectId": "proj",
        "isGitRepo": True,
        "branches": ["feature-x", "master"],
        "currentBranch": "master",
    }


def test_list_branches_detached_head_returns_null_current_branch(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "--detach", sha)

    summary = list_project_branches("proj", repo)
    assert summary["isGitRepo"] is True
    assert summary["branches"] == ["master"]
    assert summary["currentBranch"] is None


def test_list_branches_non_git_and_missing_path(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert list_project_branches("p1", plain) == {
        "projectId": "p1",
        "isGitRepo": False,
        "branches": [],
        "currentBranch": None,
    }
    assert list_project_branches("p2", tmp_path / "missing") == {
        "projectId": "p2",
        "isGitRepo": False,
        "branches": [],
        "currentBranch": None,
    }
    assert list_project_branches("p3", None) == {
        "projectId": "p3",
        "isGitRepo": False,
        "branches": [],
        "currentBranch": None,
    }


def test_verify_local_branch_exists_rejects_unsafe_and_missing(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    verify_local_branch_exists(repo, "master")

    for bad in ("", "-bad", "a..b", "a b", "bad.lock", "a\\b"):
        assert not is_safe_branch_name(bad)
        with pytest.raises(ValueError, match="Unsafe branch name"):
            verify_local_branch_exists(repo, bad)

    with pytest.raises(ValueError, match="does not exist") as exc_info:
        verify_local_branch_exists(repo, "main")
    assert str(repo) not in str(exc_info.value)
