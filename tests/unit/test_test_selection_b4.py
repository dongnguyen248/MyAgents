from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from asf.agents.base import AgentRuntime
from asf.agents.test.agent import TestAgent
from asf.agents.test.selection import select_impacted_commands
from asf.contracts.models import AgentRequest, Artifact
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.ports import CommandResult, CommandSpec, SandboxResult


def test_select_impacted_commands_ast_and_module_name(tmp_path: Path) -> None:
    (tmp_path / "src" / "asf" / "foo").mkdir(parents=True)
    (tmp_path / "src" / "asf" / "foo" / "bar.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "test_bar.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "unit" / "test_other.py").write_text(
        "from asf.foo.bar import VALUE\ndef test_val():\n    assert VALUE == 1\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "unit" / "test_unrelated.py").write_text(
        "def test_u():\n    assert True\n", encoding="utf-8"
    )

    commands = (CommandSpec(argv=("python", "-m", "pytest", "-q", "tests")),)
    changes = ChangeSet(
        changes=[FileChange(path="src/asf/foo/bar.py", operation="modify", content="VALUE = 2\n")]
    )
    res = select_impacted_commands(commands, changes, tmp_path)
    assert res.mode == "scoped"
    assert res.commands[0].argv == (
        "python",
        "-m",
        "pytest",
        "-q",
        "tests/unit/test_bar.py",
        "tests/unit/test_other.py",
    )


def test_select_impacted_commands_glob_map_and_global_fallback(tmp_path: Path) -> None:
    commands = (CommandSpec(argv=("pytest", "-q")),)
    cfg = {"testSelection": {"src/asf/api/**": ["tests/unit/test_api_service.py"]}}
    api_change = ChangeSet(
        changes=[FileChange(path="src/asf/api/app.py", operation="modify", content="x = 1\n")]
    )
    res = select_impacted_commands(commands, api_change, tmp_path, cfg)
    assert res.mode == "scoped"
    assert res.commands[0].argv == ("pytest", "-q", "tests/unit/test_api_service.py")

    global_change = ChangeSet(
        changes=[FileChange(path="pyproject.toml", operation="modify", content="[project]\n")]
    )
    fallback = select_impacted_commands(commands, global_change, tmp_path, cfg)
    assert fallback.mode == "full"
    assert fallback.commands == commands


def test_test_agent_records_scoped_selection_in_report(tmp_path: Path) -> None:
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    test_file = "tests/unit/test_new_feature.py"
    recorded: list[tuple[str, ...]] = []

    class _FakeSandbox:
        _root = tmp_path

        def run(
            self,
            commands: Any,
            changes: ChangeSet,
            ref: str,
            *,
            fail_fast: bool = True,
        ) -> SandboxResult:
            _ = (changes, ref, fail_fast)
            recorded.extend(cmd.argv for cmd in commands)
            return SandboxResult(
                commands=tuple(
                    CommandResult(exit_code=0, stdout="1 passed", stderr="", duration_ms=5)
                    for _ in commands
                )
            )

    runtime = AgentRuntime(
        models={}, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC), new_id=lambda: "id-1"
    )
    task = Artifact(
        id="t1",
        type="TASK",
        name="Task",
        version="1",
        content={"text": "Task", "tasks": [{"id": "T1"}]},
        created_by="task",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        metadata={
            "specArtifactId": "s1",
            "specVersion": "1",
            "planArtifactId": "p1",
            "planVersion": "1",
        },
    )
    code = Artifact(
        id="c1",
        type="CODE",
        name="Code",
        version="1",
        content={
            "text": "Code",
            "changeSet": {
                "changes": [
                    {
                        "path": test_file,
                        "operation": "create",
                        "content": "def test_new():\n    assert True\n",
                    }
                ]
            },
        },
        created_by="implement",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        metadata={
            "specArtifactId": "s1",
            "specVersion": "1",
            "planArtifactId": "p1",
            "planVersion": "1",
            "taskArtifactId": "t1",
            "taskVersion": "1",
            "taskItemId": "T1",
            "baseRef": "HEAD",
        },
    )
    req = AgentRequest(
        request_id="req-1",
        task_id="T1",
        project_id="p1",
        workflow_id="w1",
        agent_id="agent-test",
        input={"taskItemId": "T1"},
        artifacts=[task, code],
        context={"project": {"testCommands": [["pytest", "-q"]]}},
    )
    res = TestAgent(runtime, _FakeSandbox()).execute(req)
    assert res.status == "SUCCESS"
    assert recorded == [("pytest", "-q", test_file)]
    assert res.output["selection"] == "scoped"
    assert res.output["selectedFiles"] == [test_file]
    assert res.output["scopedWithoutFull"] is True
    assert res.output["warnings"]
    assert f"changed-test:{test_file}" in res.output["selectionReasons"]


def test_transitive_import_selection_depth_two(tmp_path: Path) -> None:
    (tmp_path / "src" / "asf").mkdir(parents=True)
    (tmp_path / "src" / "asf" / "leaf.py").write_text("LEAF = 1\n", encoding="utf-8")
    (tmp_path / "src" / "asf" / "mid.py").write_text(
        "from asf.leaf import LEAF\nMID = LEAF + 1\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "test_top.py").write_text(
        "from asf.mid import MID\ndef test_top():\n    assert MID == 2\n", encoding="utf-8"
    )
    commands = (CommandSpec(argv=("pytest", "-q")),)
    changes = ChangeSet(
        changes=[FileChange(path="src/asf/leaf.py", operation="modify", content="LEAF = 3\n")]
    )
    res = select_impacted_commands(commands, changes, tmp_path)
    assert res.mode == "scoped"
    assert res.selected_files == ("tests/unit/test_top.py",)


@pytest.mark.parametrize(
    "global_path",
    [
        "pyproject.toml",
        "conftest.py",
        "tests/conftest.py",
        "requirements.txt",
        "requirements.lock",
        ".github/workflows/ci.yml",
    ],
)
def test_global_config_changes_always_fallback_to_full_gate(
    tmp_path: Path, global_path: str
) -> None:
    commands = (CommandSpec(argv=("pytest", "-q")),)
    changes = ChangeSet(changes=[FileChange(path=global_path, operation="modify", content="x\n")])
    res = select_impacted_commands(commands, changes, tmp_path)
    assert res.mode == "full"
    assert res.commands == commands
    assert res.reasons == ("global-config-changed",)


def test_path_scoped_command_selection_dashboard_python_mixed_and_unmatched(tmp_path: Path) -> None:
    pytest_cmd = CommandSpec(argv=("pytest", "-q"))
    npm_test = CommandSpec(argv=("npm", "test"), cwd="apps/dashboard", paths=("apps/dashboard/**",))
    npm_lint = CommandSpec(
        argv=("npm", "run", "lint"), cwd="apps/dashboard", paths=("apps/dashboard/**",)
    )
    commands = (pytest_cmd, npm_test, npm_lint)

    dash_only = ChangeSet(
        changes=[FileChange(path="apps/dashboard/src/Tasks.tsx", operation="modify", content="x\n")]
    )
    dash_res = select_impacted_commands(commands, dash_only, tmp_path)
    assert dash_res.mode == "scoped"
    assert dash_res.commands == (npm_test, npm_lint)
    assert dash_res.reasons == ("all-changes-matched-command-paths",)

    py_only = ChangeSet(
        changes=[FileChange(path="src/asf/api/app.py", operation="modify", content="x = 1\n")]
    )
    py_res = select_impacted_commands(commands, py_only, tmp_path)
    assert py_res.commands == (pytest_cmd,)

    mixed = ChangeSet(
        changes=[
            FileChange(path="apps/dashboard/src/Tasks.tsx", operation="modify", content="x\n"),
            FileChange(path="src/asf/api/app.py", operation="modify", content="x = 1\n"),
        ]
    )
    mixed_res = select_impacted_commands(commands, mixed, tmp_path)
    assert mixed_res.commands == (pytest_cmd, npm_test, npm_lint)

    unmatched = ChangeSet(
        changes=[FileChange(path="docs/notes.md", operation="modify", content="hi\n")]
    )
    unmatched_res = select_impacted_commands(commands, unmatched, tmp_path)
    assert unmatched_res.commands == (pytest_cmd,)
