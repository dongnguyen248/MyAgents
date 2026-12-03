"""Shared pytest fixtures and fast git repository templates (S6)."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import pytest

_ALLOWED_TEST_FLAGS = frozenset({"ASF_RUN_SMOKE", "ASF_TEST_MARIADB", "ASF_UPDATE_GOLDENS"})

_FAST_GIT_CONFIG = (
    ("core.fsync", "false"),
    ("gc.auto", "0"),
    ("core.autocrlf", "false"),
    ("commit.gpgsign", "false"),
    ("user.email", "dev@example.com"),
    ("user.name", "Dev"),
)


def _run_git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def apply_fast_git_config(repo: Path) -> None:
    """Apply non-fsyncing, no-gc, no-gpg git settings to ``repo``."""
    for key, val in _FAST_GIT_CONFIG:
        _run_git(repo, "config", key, val)


@lru_cache(maxsize=4)
def _cached_git_template(branch: str, bare: bool) -> Path:
    root = Path(tempfile.mkdtemp(prefix="asf-git-tpl-"))
    atexit.register(shutil.rmtree, root, True)
    repo = root / "repo"
    if bare:
        _run_git(root, "init", "--bare", str(repo))
        apply_fast_git_config(repo)
        return repo
    repo.mkdir()
    _run_git(repo, "init", "-b", branch)
    apply_fast_git_config(repo)
    return repo


def copy_fast_git_repo(dest: Path, *, branch: str = "main", bare: bool = False) -> Path:
    """Create a fast git repo at ``dest`` by copying a per-worker cached template."""
    template = _cached_git_template(branch, bare)
    shutil.copytree(template, dest, dirs_exist_ok=True)
    return dest


@pytest.fixture(scope="session")
def git_template_repo() -> Path:
    """Session-scoped template git repository with fast test config."""
    return _cached_git_template("main", False)


@pytest.fixture(autouse=True)
def _hermetic_env_guard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Isolate tests from operator ASF_* env vars and local data/projects directories."""
    for key in list(os.environ):
        if (
            key.startswith("ASF_")
            and key not in _ALLOWED_TEST_FLAGS
            and not key.startswith("ASF_MARIADB_")
        ):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ASF_PROJECTS_DIR", str(tmp_path / "_hermetic_projects"))
    monkeypatch.setenv("ASF_DATA_DIR", str(tmp_path / "_hermetic_data"))
