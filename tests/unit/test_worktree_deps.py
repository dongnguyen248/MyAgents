"""Tests for worktree dependency setup (npm ci)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from asf.tools.ports import CommandSpec, SandboxApplyError
from asf.tools.worktree_deps import ensure_worktree_dependencies


def test_skips_when_no_cwd_or_no_lockfile_or_node_modules_present(tmp_path: Path) -> None:
    sub = tmp_path / "apps" / "dashboard"
    sub.mkdir(parents=True)
    with patch("asf.tools.worktree_deps.subprocess.run") as mock_run:
        ensure_worktree_dependencies(tmp_path, [CommandSpec(argv=("pytest", "-q"))], {})
        ensure_worktree_dependencies(
            tmp_path, [CommandSpec(argv=("npm", "test"), cwd="apps/dashboard")], {}
        )
        (sub / "package-lock.json").write_text("{}", encoding="utf-8")
        (sub / "node_modules").mkdir()
        ensure_worktree_dependencies(
            tmp_path, [CommandSpec(argv=("npm", "test"), cwd="apps/dashboard")], {}
        )
        mock_run.assert_not_called()


def test_runs_npm_ci_once_per_cwd_when_node_modules_missing(tmp_path: Path) -> None:
    sub = tmp_path / "apps" / "dashboard"
    sub.mkdir(parents=True)
    (sub / "package-lock.json").write_text("{}", encoding="utf-8")
    cmds = [
        CommandSpec(argv=("npm", "test"), cwd="apps/dashboard"),
        CommandSpec(argv=("npm", "run", "lint"), cwd="apps/dashboard"),
    ]
    completed = subprocess.CompletedProcess(
        args=["npm", "ci"], returncode=0, stdout=b"", stderr=b""
    )
    with patch("asf.tools.worktree_deps.subprocess.run", return_value=completed) as mock_run:
        ensure_worktree_dependencies(tmp_path, cmds, {"PATH": ""})
        assert mock_run.call_count == 1
        assert mock_run.call_args.kwargs["cwd"] == sub.resolve()


def test_timeout_and_failure_raise_sandbox_apply_error_with_details(tmp_path: Path) -> None:
    sub = tmp_path / "apps" / "dashboard"
    sub.mkdir(parents=True)
    (sub / "package-lock.json").write_text("{}", encoding="utf-8")
    spec = CommandSpec(argv=("npm", "test"), cwd="apps/dashboard", timeout_seconds=120)

    with (
        patch(
            "asf.tools.worktree_deps.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["npm", "ci"], timeout=120),
        ),
        pytest.raises(SandboxApplyError, match="timed out") as exc_info,
    ):
        ensure_worktree_dependencies(tmp_path, [spec], {"PATH": ""})
    assert exc_info.value.details.get("dependencySetup") is True

    failed = subprocess.CompletedProcess(
        args=["npm", "ci"], returncode=1, stdout=b"", stderr=b"ECONNRESET network error"
    )
    with (
        patch("asf.tools.worktree_deps.subprocess.run", return_value=failed),
        pytest.raises(SandboxApplyError, match="ECONNRESET network error") as exc_info2,
    ):
        ensure_worktree_dependencies(tmp_path, [spec], {"PATH": ""})
    assert exc_info2.value.details.get("reason") == "EXIT_1"
