from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytest.importorskip("fastapi")

from asf.api.sandbox_diagnostics import collect_sandbox_diagnostics
from asf.configuration.project import ProjectProfile


def test_diagnostics_reports_effective_timeout_stage_and_full_suite_warning() -> None:
    class _Svc:
        _project_profiles = {
            "p1": {
                "configuration": {
                    "sandboxPython": "backend",
                    "testCommands": [
                        [
                            "python",
                            "-m",
                            "pytest",
                            "-q",
                        ],
                        {
                            "argv": ["pytest", "-q", "tests/unit"],
                            "timeoutSeconds": 600,
                            "stage": "full",
                        },
                    ],
                },
                "repository": {},
            }
        }

    diag = collect_sandbox_diagnostics(_Svc(), "p1")
    assert diag["testCommands"] == [
        {
            "argv": ["python", "-m", "pytest", "-q"],
            "effectiveTimeoutSeconds": 300,
            "stage": "gate",
        },
        {
            "argv": ["pytest", "-q", "tests/unit"],
            "effectiveTimeoutSeconds": 600,
            "stage": "full",
        },
    ]
    assert any("300s" in w and "stage/timeoutSeconds" in w for w in diag["warnings"])


def test_myagent_example_yaml_loads_and_validates() -> None:
    raw = yaml.safe_load(Path("docs/projects/myagent.example.yaml").read_text(encoding="utf-8"))
    profile = ProjectProfile.model_validate(raw)
    assert profile.id == "myagent-example"
    assert len(profile.configuration["testCommands"]) == 3
    assert profile.configuration["testCommands"][0]["stage"] == "gate"
    assert profile.configuration["testCommands"][1]["stage"] == "full"
