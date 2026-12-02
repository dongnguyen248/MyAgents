from __future__ import annotations

from datetime import UTC, datetime

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.demo import DemoFactoryService
from asf.contracts.models import Artifact
from asf.orchestrator.env_failure import classify_test_env_failure

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def test_default_test_commands_infers_from_technology_or_fails_on_missing(tmp_path) -> None:
    svc = object.__new__(DemoFactoryService)
    svc._projects_dir = tmp_path
    svc._project_profiles = {
        "ts-proj": {},
        "java-proj": {},
        "empty-proj": {},
    }
    svc._projects = {
        "ts-proj": {"technologies": ["typescript", "react"]},
        "java-proj": {"technologies": ["java"]},
        "empty-proj": {"technologies": []},
    }
    assert svc._default_test_commands("ts-proj") == [["npm", "test"]]
    assert svc._default_test_commands("java-proj") == [["mvn", "test"]]
    with pytest.raises(ValueError, match="NO_TEST_COMMANDS"):
        svc._default_test_commands("empty-proj")


def test_cross_stack_unrelated_supports_configured_stack_roots() -> None:
    code = Artifact(
        id="c1",
        type="CODE",
        name="code",
        version="1",
        created_by="agent-implement",
        created_at=NOW,
        content={
            "changeSet": {
                "changes": [
                    {"path": "frontend/src/App.tsx", "operation": "modify", "content": "x\n"}
                ]
            }
        },
        metadata={"stackRoots": ["frontend/"]},
    )
    report = Artifact(
        id="r1",
        type="TEST_REPORT",
        name="report",
        version="1",
        created_by="agent-test",
        created_at=NOW,
        content={
            "report": {
                "verdict": "FAIL",
                "commands": [
                    {
                        "argv": ["pytest", "-q"],
                        "exitCode": 1,
                        "stdout": "FAILED tests/unit/test_api.py::test_x - AssertionError",
                        "stderr": "",
                    }
                ],
            }
        },
    )
    is_env, _ = classify_test_env_failure(report, code)
    assert is_env is True
