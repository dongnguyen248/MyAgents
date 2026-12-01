"""Tests for pre-push file filtering, secret scanning, and staging (T018)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from asf.integrations.hosting.pre_push_check import (
    validate_changesets_for_push,
    validate_worktree_for_push,
)
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.worktree import GitWorktreeWorkspace
from asf.tools.worktree_retention import commit_changeset_paths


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


def test_secret_scan_across_all_item_checkpoints_blocks_push() -> None:
    fake_secret = "glpat-" + ("x" * 24)
    cs1 = ChangeSet(
        changes=[FileChange(path="a.py", operation="create", content=f"TOKEN = '{fake_secret}'\n")]
    )
    cs2 = ChangeSet(changes=[FileChange(path="b.py", operation="create", content="OK = 1\n")])
    errors = validate_changesets_for_push([cs1, cs2])
    assert any("secret" in err.lower() for err in errors)


def test_env_blocked_while_env_example_and_sample_allowed() -> None:
    cs_bad = ChangeSet(changes=[FileChange(path=".env", operation="create", content="FOO=bar\n")])
    assert any(".env" in err for err in validate_changesets_for_push([cs_bad]))

    cs_ok = ChangeSet(
        changes=[
            FileChange(path=".env.example", operation="create", content="FOO=\n"),
            FileChange(path=".env.sample", operation="create", content="BAR=\n"),
        ]
    )
    assert validate_changesets_for_push([cs_ok]) == []


def test_binary_oversize_and_file_count_cap(tmp_path: Path) -> None:
    wt = tmp_path / "wt_bin"
    wt.mkdir()
    _git(wt, "init", "-b", "main")
    _git(wt, "config", "user.name", "Test")
    _git(wt, "config", "user.email", "test@local")
    (wt / "init.txt").write_text("ok\n", encoding="utf-8")
    _git(wt, "add", "init.txt")
    _git(wt, "commit", "-m", "init")
    _git(wt, "checkout", "-b", "asf/run-1")
    (wt / "bin.dat").write_bytes(b"abc\x00def")
    _git(wt, "add", "bin.dat")
    _git(wt, "commit", "-m", "add bin")
    assert any("binary" in err.lower() for err in validate_worktree_for_push(wt, "main"))

    cs_big = ChangeSet(
        changes=[FileChange(path="big.txt", operation="create", content="a" * (1024 * 1024 + 1))]
    )
    assert any(
        "1 mb" in err.lower() or "size" in err.lower()
        for err in validate_changesets_for_push([cs_big])
    )

    batches = [
        ChangeSet(
            changes=[
                FileChange(path=f"b{b}_f{i}.py", operation="create", content="x = 1\n")
                for i in range(41)
            ]
        )
        for b in range(5)
    ]
    assert any("200" in err for err in validate_changesets_for_push(batches))


def test_worktree_stages_only_changeset_paths_and_excludes_ignored(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@local")
    (repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    ws = GitWorktreeWorkspace(tmp_path / "wt")
    wt = ws.ensure(repo, "proj", "run-1", "main")
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    (wt / "debug.log").write_text("ignored\n", encoding="utf-8")
    (wt / "unlisted.txt").write_text("not in changeset\n", encoding="utf-8")

    excluded = commit_changeset_paths(wt, "commit item", ["app.py", "debug.log"])
    assert "debug.log" in excluded
    committed = _git(wt, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert "app.py" in committed
    assert "debug.log" not in committed
    assert "unlisted.txt" not in committed
    assert validate_worktree_for_push(wt, "main") == []
