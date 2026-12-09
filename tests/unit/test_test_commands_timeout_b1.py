from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from asf.agents.base import AgentRuntime
from asf.agents.test.agent import (
    TestAgent,
    checked_test_commands,
    checked_test_step_timeout,
    serialize_test_commands,
)
from asf.common.constants.limits import (
    DEFAULT_COMMAND_TIMEOUT_SECONDS,
    MAX_COMMAND_TIMEOUT_SECONDS,
    MAX_TEST_STEP_TIMEOUT_SECONDS,
    MIN_COMMAND_TIMEOUT_SECONDS,
)
from asf.configuration.project import ProjectProfile
from asf.contracts.models import AgentRequest, Artifact
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.local import LocalSandbox
from asf.tools.ports import CommandResult, CommandSpec, SandboxResult, SandboxRunOptions


def test_limits_constants_match_b_t1_bounds() -> None:
    assert DEFAULT_COMMAND_TIMEOUT_SECONDS == 300
    assert MIN_COMMAND_TIMEOUT_SECONDS == 5
    assert MAX_COMMAND_TIMEOUT_SECONDS == 3600
    assert MAX_TEST_STEP_TIMEOUT_SECONDS == 7200


def test_checked_test_commands_supports_legacy_and_object_entries() -> None:
    specs = checked_test_commands(
        [
            ["pytest", "-q"],
            {"argv": ["pytest", "tests/integration"], "timeoutSeconds": 900, "stage": "full"},
            {"argv": ["npm", "test"], "stage": "ci-only"},
        ]
    )
    assert specs[0] == CommandSpec(argv=("pytest", "-q"), timeout_seconds=300, stage="gate")
    assert specs[1] == CommandSpec(
        argv=("pytest", "tests/integration"),
        timeout_seconds=900,
        stage="full",
    )
    assert specs[2] == CommandSpec(argv=("npm", "test"), timeout_seconds=300, stage="ci-only")
    assert serialize_test_commands(specs) == [
        ["pytest", "-q"],
        {"argv": ["pytest", "tests/integration"], "timeoutSeconds": 900, "stage": "full"},
        {"argv": ["npm", "test"], "timeoutSeconds": 300, "stage": "ci-only"},
    ]


@pytest.mark.parametrize(
    "bad_entry",
    [
        {"argv": ["pytest"], "timeoutSeconds": 4},
        {"argv": ["pytest"], "timeoutSeconds": 3601},
        {"argv": ["pytest"], "timeoutSeconds": True},
        {"argv": ["pytest"], "stage": "smoke"},
        {"argv": ["pytest"], "timeout_seconds": 60},
        {"argv": ["pytest"], "cwd": "../outside"},
        {"argv": ["pytest"], "cwd": "/abs/path"},
        {"argv": ["pytest"], "cwd": "C:\\repo"},
        {"argv": ["pytest"], "cwd": ""},
        {"argv": ["pytest"], "cwd": "."},
        {"argv": ["pytest"], "paths": []},
        {"argv": ["pytest"], "paths": "apps/**"},
        {"argv": ["pytest"], "paths": ["../escape/**"]},
        {"argv": ["pytest"], "paths": ["/abs/**"]},
        "pytest -q",
    ],
)
def test_checked_test_commands_rejects_invalid_object_fields(bad_entry: Any) -> None:
    with pytest.raises(ValueError):
        checked_test_commands([bad_entry])


def test_checked_test_commands_round_trips_cwd_and_paths() -> None:
    specs = checked_test_commands(
        [
            {
                "argv": ["npm", "test"],
                "cwd": "./apps/dashboard/",
                "paths": ["./apps/dashboard/**"],
                "timeoutSeconds": 120,
            }
        ]
    )
    assert specs[0] == CommandSpec(
        argv=("npm", "test"),
        timeout_seconds=120,
        stage="gate",
        cwd="apps/dashboard",
        paths=("apps/dashboard/**",),
    )
    assert serialize_test_commands(specs) == [
        {
            "argv": ["npm", "test"],
            "timeoutSeconds": 120,
            "stage": "gate",
            "cwd": "apps/dashboard",
            "paths": ["apps/dashboard/**"],
        }
    ]


def test_myagent_scoped_test_commands_profile_configuration_validates() -> None:
    profile = ProjectProfile.model_validate(
        {
            "id": "myagent",
            "name": "MyAgent",
            "repository": {"provider": "github", "url": "https://github.com/example/myagents.git"},
            "technology": {"backend": ["python"], "frontend": ["react", "typescript"]},
            "workflow": "software-development",
            "configuration": {
                "testCommands": [
                    {
                        "argv": ["npm", "test"],
                        "cwd": "apps/dashboard",
                        "paths": ["apps/dashboard/**"],
                        "timeoutSeconds": 120,
                        "stage": "gate",
                    },
                    {
                        "argv": ["npm", "run", "lint"],
                        "cwd": "apps/dashboard",
                        "paths": ["apps/dashboard/**"],
                        "timeoutSeconds": 120,
                        "stage": "gate",
                    },
                    {
                        "argv": ["npm", "run", "typecheck"],
                        "cwd": "apps/dashboard",
                        "paths": ["apps/dashboard/**"],
                        "timeoutSeconds": 120,
                        "stage": "gate",
                    },
                    {
                        "argv": ["python", "-m", "pytest", "-q", "-x", "-m", "not slow"],
                        "timeoutSeconds": 600,
                        "stage": "gate",
                    },
                    {
                        "argv": ["python", "-m", "pytest", "-q", "-m", "slow"],
                        "timeoutSeconds": 1800,
                        "stage": "full",
                    },
                ]
            },
        }
    )
    specs = checked_test_commands(profile.configuration["testCommands"])
    assert len(specs) == 5
    assert [s.cwd for s in specs[:3]] == ["apps/dashboard", "apps/dashboard", "apps/dashboard"]


def test_checked_test_step_timeout_bounds() -> None:
    assert checked_test_step_timeout(None) is None
    assert checked_test_step_timeout(5) == 5
    assert checked_test_step_timeout(7200) == 7200
    for bad in (4, 7201, True, "60"):
        with pytest.raises(ValueError):
            checked_test_step_timeout(bad)


def test_project_profile_validates_test_commands_and_step_timeout() -> None:
    base = {
        "id": "p1",
        "name": "P1",
        "repository": {"provider": "git", "url": "https://example.invalid/repo.git"},
        "technology": {"language": "python"},
        "workflow": "software-development",
    }
    valid = ProjectProfile.model_validate(
        {
            **base,
            "configuration": {
                "testCommands": [
                    {"argv": ["pytest", "-q"], "timeoutSeconds": 600, "stage": "gate"}
                ],
                "testStepTimeoutSeconds": 1800,
            },
        }
    )
    assert valid.configuration["testStepTimeoutSeconds"] == 1800

    with pytest.raises(ValueError):
        ProjectProfile.model_validate({**base, "configuration": {"testStepTimeoutSeconds": 9999}})

    with pytest.raises(ValueError):
        ProjectProfile.model_validate(
            {**base, "configuration": {"testCommands": [{"argv": ["pytest"], "timeoutSeconds": 2}]}}
        )


def test_local_sandbox_enforces_cumulative_step_timeout(tmp_path: Path) -> None:
    sandbox = LocalSandbox(tmp_path)
    specs = (
        CommandSpec(
            argv=(sys.executable, "-c", "import time; time.sleep(0.6)"), timeout_seconds=10
        ),
        CommandSpec(
            argv=(sys.executable, "-c", "import time; time.sleep(0.6)"), timeout_seconds=10
        ),
        CommandSpec(argv=(sys.executable, "-c", "print('third')"), timeout_seconds=10),
    )
    result = sandbox.run_with_options(
        specs,
        ChangeSet(changes=[FileChange(path="a.txt", operation="create", content="x\n")]),
        "HEAD",
        SandboxRunOptions(fail_fast=False, step_timeout_seconds=1),
    )
    assert len(result.commands) == 3
    assert any(cmd.timed_out or cmd.skipped for cmd in result.commands[1:])


def test_test_agent_forwards_step_timeout_to_sandbox() -> None:
    captured: list[int | None] = []

    class _FakeSandbox:
        def run_with_options(
            self,
            commands: Any,
            changes: ChangeSet,
            ref: str,
            options: SandboxRunOptions,
        ) -> SandboxResult:
            _ = (commands, changes, ref)
            captured.append(options.step_timeout_seconds)
            return SandboxResult(
                commands=(CommandResult(exit_code=0, stdout="1 passed", stderr="", duration_ms=5),)
            )

    runtime = AgentRuntime(
        models={}, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC), new_id=lambda: "id-1"
    )
    agent = TestAgent(runtime, _FakeSandbox())
    code_artifact = Artifact(
        id="c1",
        type="CODE",
        name="Code",
        version="1",
        content={
            "text": "Code",
            "changeSet": {"changes": [{"path": "a.py", "operation": "create", "content": "x=1\n"}]},
        },
        created_by="implement",
        created_at="2026-01-01T00:00:00Z",
        metadata={
            "specArtifactId": "spec-1",
            "specVersion": "1",
            "planArtifactId": "plan-1",
            "planVersion": "1",
            "taskArtifactId": "t1",
            "taskVersion": "1",
            "taskItemId": "T1",
            "baseRef": "HEAD",
        },
    )
    task_artifact = Artifact(
        id="t1",
        type="TASK",
        name="Task",
        version="1",
        content={"text": "Task", "tasks": [{"id": "T1"}]},
        created_by="task",
        created_at="2026-01-01T00:00:00Z",
        metadata={
            "specArtifactId": "spec-1",
            "specVersion": "1",
            "planArtifactId": "plan-1",
            "planVersion": "1",
        },
    )
    req = AgentRequest(
        request_id="r1",
        agent_id="agent-test",
        taskId="T1",
        projectId="p1",
        workflowId="w1",
        input={"taskItemId": "T1"},
        artifacts=[task_artifact, code_artifact],
        context={
            "project": {
                "testCommands": [{"argv": ["pytest", "-q"], "timeoutSeconds": 600}],
                "testStepTimeoutSeconds": 1200,
            }
        },
    )
    res = agent.execute(req)
    assert res.status == "SUCCESS"
    assert captured == [1200]
