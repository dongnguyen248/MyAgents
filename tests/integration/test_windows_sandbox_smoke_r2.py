"""R2 Windows smoke test: fresh GitWorktreeWorkspace + LocalSandbox verification."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from scripts.verify_sandbox_env import verify_fresh_worktree

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.windows_smoke
def test_fresh_worktree_sandbox_env_succeeds_with_venv_python() -> None:
    ok, report = verify_fresh_worktree(
        repo_root=_REPO_ROOT,
        sandbox_python=sys.executable,
    )
    assert ok is True, report
    assert "OK" in report
    assert "tests/" in report


@pytest.mark.windows_smoke
def test_fresh_worktree_reports_clear_env_failure_without_extras(tmp_path: Path) -> None:
    fake_py = tmp_path / "python.bat" if sys.platform == "win32" else tmp_path / "python"
    if sys.platform == "win32":
        fake_py.write_text(
            "@echo off\r\n"
            "echo ModuleNotFoundError: No module named 'fastapi' 1>&2\r\n"
            "exit /b 1\r\n",
            encoding="utf-8",
        )
    else:
        fake_py.write_text(
            "#!/bin/sh\necho \"ModuleNotFoundError: No module named 'fastapi'\" >&2\nexit 1\n",
            encoding="utf-8",
        )
        fake_py.chmod(0o755)

    ok, report = verify_fresh_worktree(
        repo_root=_REPO_ROOT,
        sandbox_python=str(fake_py),
    )
    assert ok is False
    assert "sandboxPython" in report
