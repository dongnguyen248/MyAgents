from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from asf.agents.test.agent import TestAgent
from asf.agents.test.selection import select_targeted_commands
from asf.tools.changeset import ChangeSet
from asf.tools.local import LocalSandbox, SandboxSettings
from asf.tools.map_wrap import MapSandbox
from asf.tools.ports import CommandSpec
from tests.unit.test_test_agent import FakeSandbox, request, runtime


def _changes(path: str, content: str, operation: str = "create") -> ChangeSet:
    return ChangeSet.model_validate(
        {"changes": [{"path": path, "operation": operation, "content": content}]}
    )


@pytest.mark.parametrize(
    "path,content",
    [
        ("../test_bad.py", "def test_bad(): pass"),
        (".github/test_bad.py", "def test_bad(): pass"),
        ("C:dir/test_bad.py", "def test_bad(): pass"),
        ("tests/test_bad.py::test_case.py", "def test_bad(): pass"),
        ("tests/test_bad.py", "def test_bad(:"),
        ("tests/test_bad.py", "pass"),
        ("tests/conftest.py", "def test_bad(): pass"),
    ],
)
def test_unsuitable_test_files_do_not_narrow(path: str, content: str) -> None:
    assert (
        select_targeted_commands((CommandSpec(("pytest", "-q")),), _changes(path, content)) is None
    )


@pytest.mark.parametrize(
    "commands",
    [
        (CommandSpec(("pytest", "tests")),),
        (CommandSpec(("pytest", "-k", "keyword")),),
        (CommandSpec(("python", "-m", "unittest")),),
        (CommandSpec(("pytest", "-q")), CommandSpec(("other",))),
        (CommandSpec((r".\pytest", "--collect-only")),),
        (CommandSpec(("tools/pytest", "-q")),),
    ],
)
def test_explicit_or_unrecognized_commands_are_not_narrowed(
    commands: tuple[CommandSpec, ...],
) -> None:
    assert (
        select_targeted_commands(commands, _changes("test_new.py", "def test_new(): pass")) is None
    )


def test_unsafe_candidate_does_not_get_ignored_next_to_valid_test() -> None:
    changes = ChangeSet.model_validate(
        {
            "changes": [
                {"path": "test_good.py", "operation": "create", "content": "def test_good(): pass"},
                {
                    "path": "../test_bad.py",
                    "operation": "create",
                    "content": "def test_bad(): pass",
                },
            ]
        }
    )
    assert select_targeted_commands((CommandSpec(("pytest",)),), changes) is None


def test_deleted_tests_are_not_selected() -> None:
    changes = ChangeSet.model_validate(
        {"changes": [{"path": "tests/test_removed.py", "operation": "delete"}]}
    )
    assert select_targeted_commands((CommandSpec(("pytest",)),), changes) is None


def test_modified_test_is_selected() -> None:
    changes = _changes(
        "tests/test_existing.py", "class TestFeature:\n    def test_value(self): pass", "modify"
    )
    selected = select_targeted_commands((CommandSpec(("pytest", "-q")),), changes)
    assert selected is not None
    assert selected[0].argv == ("pytest", "-q", "--", "tests/test_existing.py")
    assert selected[0].pytest_no_tests_fallback == ("pytest", "-q")


def test_adapter_without_safe_fallback_runs_configured_command() -> None:
    req = request()
    assert isinstance(req.artifacts[1].content, dict)
    req.artifacts[1].content["changeSet"]["changes"][0]["content"] = "def test_new(): pass"
    sandbox = FakeSandbox()
    result = TestAgent(runtime(), sandbox).execute(req)
    assert result.status == "SUCCESS"
    assert sandbox.calls[0][0][0].argv == ("pytest", "-q")


def _run_real(tmp_path: Path, content: str) -> dict[str, Any]:
    req = request([["python", "-m", "pytest", "-q"]])
    assert isinstance(req.artifacts[1].content, dict)
    req.artifacts[1].content["changeSet"]["changes"][0]["content"] = content
    settings = SandboxSettings(python_executable=sys.executable)
    result = TestAgent(runtime(), LocalSandbox(tmp_path, settings=settings)).execute(req)
    assert result.status == "SUCCESS"
    assert isinstance(result.output, dict)
    return result.output


def test_runs_only_reviewed_changed_test(tmp_path: Path) -> None:
    (tmp_path / "test_existing.py").write_text("def test_existing(): assert False\n")
    report = _run_real(tmp_path, "def test_new(): assert True\n")
    assert report["verdict"] == "PASS"
    assert "targeted generated tests" in report["summary"]
    assert report["commands"][0]["argv"] == ["python", "-m", "pytest", "-q", "--", "test_app.py"]
    assert "1 passed" in report["commands"][0]["stdout"]


def test_failure_does_not_fall_back_to_passing_suite(tmp_path: Path) -> None:
    (tmp_path / "test_existing.py").write_text("def test_existing(): assert True\n")
    report = _run_real(
        tmp_path, "import sys\ndef test_new():\n    print(sys.executable)\n    assert False\n"
    )
    assert report["verdict"] == "FAIL"
    assert "targeted generated tests" in report["summary"]
    assert "test_existing" not in report["commands"][0]["stdout"]
    assert sys.executable in report["commands"][0]["stdout"]


def test_no_collection_falls_back_without_reapplying_changes(tmp_path: Path) -> None:
    (tmp_path / "test_existing.py").write_text("def test_existing(): assert True\n")
    report = _run_real(tmp_path, "__test__ = False\ndef test_hidden(): assert False\n")
    assert report["verdict"] == "PASS"
    assert "configured suite after targeted tests collected nothing" in report["summary"]
    assert report["commands"][0]["argv"] == ["python", "-m", "pytest", "-q"]
    assert "1 passed" in report["commands"][0]["stdout"]


def test_map_wrapper_preserves_safe_fallback_capability(tmp_path: Path) -> None:
    (tmp_path / "test_existing.py").write_text("def test_existing(): assert True\n")
    req = request([["python", "-m", "pytest", "-q"]])
    assert isinstance(req.artifacts[1].content, dict)
    req.artifacts[1].content["changeSet"]["changes"][0]["content"] = (
        "__test__ = False\ndef test_hidden(): assert False\n"
    )
    sandbox = MapSandbox(
        LocalSandbox(tmp_path, settings=SandboxSettings(python_executable=sys.executable))
    )
    result = TestAgent(runtime(), sandbox).execute(req)
    assert result.status == "SUCCESS"
    assert result.output["verdict"] == "PASS"
    assert "configured suite after targeted tests collected nothing" in result.output["summary"]
