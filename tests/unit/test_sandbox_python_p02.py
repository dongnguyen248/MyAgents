from __future__ import annotations

import sys
from pathlib import Path

import pytest

from asf.tools.changeset import ChangeSet
from asf.tools.local import (
    CommandResult,
    LocalSandbox,
    SandboxResult,
    SandboxSettings,
    build_sandbox_env,
)
from asf.tools.ports import CommandSpec

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_start_ps1_prepends_venv_scripts_to_path() -> None:
    text = (REPO_ROOT / "start.ps1").read_text(encoding="utf-8")
    assert ".venv\\Scripts" in text
    assert "env:PATH" in text


def test_build_sandbox_env_prepends_python_dir_windows_and_posix(
    tmp_path: Path,
) -> None:
    from asf.tools.sandbox_python import prepend_python_path

    win_py = str(tmp_path / ".venv" / "Scripts" / "python.exe")
    env_win = prepend_python_path(
        build_sandbox_env(
            {"Path": r"C:\Windows\System32"},
            (),
            {},
            home=str(tmp_path),
        ),
        win_py,
    )
    path_key = next(k for k in env_win if k.upper() == "PATH")
    assert env_win[path_key].startswith(str(tmp_path / ".venv" / "Scripts"))

    posix_py = "/opt/asf-venv/bin/python3.12"
    env_posix = prepend_python_path(
        build_sandbox_env(
            {"PATH": "/usr/bin:/bin"},
            (),
            {},
            home=str(tmp_path),
        ),
        posix_py,
    )
    assert env_posix["PATH"].startswith("/opt/asf-venv/bin")


def test_resolve_sandbox_python_validates_modes_and_paths(tmp_path: Path) -> None:
    from asf.tools.local import resolve_sandbox_python

    assert resolve_sandbox_python(None, project_id="p1") is None
    assert resolve_sandbox_python("inherit", project_id="p1") is None
    assert resolve_sandbox_python("backend", project_id="p1") == sys.executable

    fake_py = tmp_path / "python.exe"
    fake_py.write_text("", encoding="utf-8")
    fake_py.chmod(0o755)
    normalized = resolve_sandbox_python(str(fake_py).replace("\\", "/"), project_id="p1")
    assert normalized == str(fake_py)

    with pytest.raises(ValueError, match="absolute"):
        resolve_sandbox_python("relative/python.exe", project_id="p1")
    with pytest.raises(ValueError, match="absolute"):
        resolve_sandbox_python(str(tmp_path), project_id="p1")

    assert resolve_sandbox_python(None, project_id="p1") is None
    assert resolve_sandbox_python("inherit", project_id="p1") is None
    assert resolve_sandbox_python("backend", project_id="p1") == sys.executable

    fake_exe = tmp_path / "python"
    fake_exe.write_text("", encoding="utf-8")
    fake_exe.chmod(0o755)
    assert resolve_sandbox_python(str(fake_exe), project_id="p1") == str(fake_exe)

    with pytest.raises(ValueError, match="sandboxPython"):
        resolve_sandbox_python("relative/python", project_id="p1")
    with pytest.raises(ValueError, match="sandboxPython"):
        resolve_sandbox_python(str(tmp_path / "missing_python"), project_id="p1")


def test_sandbox_settings_carries_python_executable() -> None:
    settings = SandboxSettings(python_executable="/opt/venv/bin/python")
    assert settings.python_executable == "/opt/venv/bin/python"


def test_sandbox_captures_interpreter_and_modules_beyond_output_limit(tmp_path: Path) -> None:
    sandbox = LocalSandbox(
        tmp_path,
        settings=SandboxSettings(python_executable=sys.executable, python_source="backend"),
    )
    script = (
        "import sys; print('x' * 5000); "
        "print(\"ModuleNotFoundError: No module named 'fastapi'\"); "
        "print(\"ModuleNotFoundError: No module named 'httpx'\"); sys.exit(2)"
    )
    result = sandbox._run_commands([CommandSpec(("python", "-c", script), output_limit_bytes=128)])
    command = result.commands[0]
    assert command.interpreter == sys.executable
    assert command.interpreter_source == "backend"
    assert command.stdout_truncated
    assert command.missing_modules == ("fastapi", "httpx")


def test_preflight_sandbox_python_reports_missing_module_and_interpreter() -> None:
    from asf.orchestrator.sandbox_preflight import check_sandbox_python_preflight

    class _FakeSandbox:
        def run(self, commands, changes: ChangeSet, ref: str, *, fail_fast: bool = True):
            del changes, ref, fail_fast
            results = []
            for spec in commands:
                if "-c" in spec.argv:
                    results.append(
                        CommandResult(
                            exit_code=0,
                            stdout="/usr/bin/python3\n",
                            stderr="",
                            duration_ms=5,
                        )
                    )
                else:
                    results.append(
                        CommandResult(
                            exit_code=2,
                            stdout="",
                            stderr="ModuleNotFoundError: No module named 'fastapi'",
                            duration_ms=10,
                        )
                    )
            return SandboxResult(commands=tuple(results))

    ok, msg = check_sandbox_python_preflight(
        _FakeSandbox(),
        [["python", "-m", "pytest", "-q"]],
    )
    assert ok is False
    assert "fastapi" in msg
    assert "/usr/bin/python3" in msg
