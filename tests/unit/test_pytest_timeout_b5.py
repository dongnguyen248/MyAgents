from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

from asf.agents.base import AgentRuntime
from asf.agents.test.agent import TestAgent
from asf.contracts.models import AgentRequest, Artifact
from asf.tools.local import LocalSandbox, SandboxSettings


def test_pytest_timeout_aborts_hanging_test_and_continues_suite(tmp_path: Path) -> None:
    test_file = tmp_path / "test_hang.py"
    test_file.write_text(
        "import time\n\n"
        "def test_hangs():\n"
        "    time.sleep(3)\n\n"
        "def test_after():\n"
        "    assert True\n",
        encoding="utf-8",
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
                "changes": [{"path": "a.py", "operation": "create", "content": "x = 1\n"}]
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
        context={
            "project": {
                "testCommands": [
                    [
                        "python",
                        "-m",
                        "pytest",
                        "-q",
                        "--timeout=1",
                        "--timeout-method=thread",
                        "test_hang.py",
                    ]
                ]
            }
        },
    )
    sandbox = LocalSandbox(
        tmp_path,
        settings=SandboxSettings(python_executable=sys.executable, python_source="explicit"),
    )
    res = TestAgent(runtime, sandbox).execute(req)
    assert res.status == "SUCCESS"
    assert res.output["verdict"] == "FAIL"
    stdout = res.output["commands"][0]["stdout"]
    assert "Timeout" in stdout
    assert "test_hangs" in stdout
    assert "time.sleep(3)" in stdout
