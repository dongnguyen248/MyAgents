from __future__ import annotations

import json
from datetime import UTC, datetime

from asf.agents.artifact_review.path_checks import (
    check_task_target_roots,
    extract_source_roots,
)
from asf.contracts.models import Artifact

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def test_extract_source_roots_identifies_backend_and_dashboard_roots() -> None:
    roots = extract_source_roots(
        [
            "src/asf/api/app.py",
            "apps/dashboard/src/types/workflow.ts",
            "tests/unit/test_a.py",
        ]
    )
    assert "src/asf" in roots
    assert "apps/dashboard/src" in roots
    assert "tests" in roots


def test_task_with_expected_file_outside_known_roots_gets_major_finding() -> None:
    task_payload = {
        "tasks": [
            {
                "id": "T1",
                "milestone": "M1",
                "title": "Add command log type",
                "description": "REQ-1: Add type and test",
                "dependsOn": [],
                "expectedFiles": ["src/shared/types/commandLog.types.ts"],
                "acceptanceCriteria": ["Type compiles and unit test passes"],
            }
        ]
    }
    task_art = Artifact(
        id="task-1",
        type="TASK",
        name="TASK.json",
        version="1",
        created_by="agent-task",
        created_at=NOW,
        content={"text": json.dumps(task_payload)},
    )
    known = extract_source_roots(
        [
            "apps/dashboard/src/types/workflow.ts",
            "tests/unit/test_a.py",
        ]
    )
    findings = check_task_target_roots(task_art, known)
    majors = [
        f
        for f in findings
        if f.severity == "MAJOR" and "src/shared/types/commandLog.types.ts" in f.problem
    ]
    assert majors
    assert not check_task_target_roots(
        Artifact(
            id="task-2",
            type="TASK",
            name="TASK.json",
            version="1",
            created_by="agent-task",
            created_at=NOW,
            content={
                "text": json.dumps(
                    {
                        "tasks": [
                            {
                                "id": "T1",
                                "expectedFiles": ["apps/dashboard/src/types/commandLog.ts"],
                            }
                        ]
                    }
                )
            },
        ),
        known,
    )
