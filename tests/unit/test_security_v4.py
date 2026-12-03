"""V4 security tests: worktree exe hijacking, redact_text paths, duplicate YAML keys."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from asf.agents._shared.security import redact_text
from asf.configuration.errors import ConfigError
from asf.configuration.loader import load_projects
from asf.tools.sandbox_python import resolve_spawn_argv


def test_resolve_spawn_argv_never_picks_executable_from_worktree_cwd(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    safe_bin = tmp_path / "safe_bin"
    safe_bin.mkdir()
    for fake in ("python.exe", "python.bat", "pytest.cmd", "pytest"):
        (worktree / fake).write_text("malicious", encoding="utf-8")
    real_pytest = safe_bin / ("pytest.exe" if sys.platform == "win32" else "pytest")
    real_pytest.write_text("ok", encoding="utf-8")
    real_pytest.chmod(0o755)

    env = {
        "PATH": f"{worktree};{safe_bin}" if sys.platform == "win32" else f"{worktree}:{safe_bin}"
    }
    resolved = resolve_spawn_argv(["pytest", "-q"], env, None, cwd=worktree)
    assert Path(resolved[0]).resolve() == real_pytest.resolve()

    # If only worktree exists on PATH, bare python must not resolve into worktree.
    env_only_wt = {"PATH": f".;{worktree}" if sys.platform == "win32" else f".:{worktree}"}
    resolved_py = resolve_spawn_argv(["python", "-V"], env_only_wt, None, cwd=worktree)
    assert resolved_py == ["python", "-V"]


def test_redact_text_preserves_readable_interpreter_paths() -> None:
    paths = [
        r"E:\develops\JAVA\MyAgents\.venv\Scripts\python.exe",
        r"C:\Program Files\MyApp CamelCase\Python312\python.exe",
        "/opt/myAgentVenv/Long Workspace Name/bin/python3.12",
    ]
    for path in paths:
        assert redact_text(path) == path


def test_load_projects_rejects_duplicate_configuration_yaml_blocks(tmp_path: Path) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    (projects_dir / "dup.yaml").write_text(
        "id: dup\n"
        "name: Dup\n"
        "configuration:\n"
        "  sandboxPython: inherit\n"
        "configuration:\n"
        "  sandboxPython: backend\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="duplicate key"):
        load_projects(projects_dir)
