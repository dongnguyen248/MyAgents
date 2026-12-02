"""R3 regression test: redacted TEST_REPORT shape from historical run cb79a9b9."""

from __future__ import annotations

from datetime import UTC, datetime

from asf.contracts.models import Artifact
from asf.orchestrator.env_failure import classify_test_env_failure_details


def test_cb79a9b9_artifact_shape_classifies_missing_fastapi_as_env_failure() -> None:
    stdout = (
        "=================================== ERRORS ====================================\n"
        "____________ ERROR collecting tests/integration/test_api_chain.py _____________\n"
        "Traceback:\n"
        "D:\\anaconda3\\Lib\\importlib\\__init__.py:88: in import_module\n"
        "tests\\integration\\test_api_chain.py:5: in <module>\n"
        "    from fastapi.testclient import TestClient\n"
        "E   ModuleNotFoundError: No module named 'fastapi'\n"
        "============================== warnings summary ===============================\n"
        "src\\asf\\orchestrator\\test_ops.py:52: PytestCollectionWarning: cannot collect\n"
        "=========================== short test summary info ===========================\n"
        "ERROR tests/integration/test_api_chain.py\n"
        "!!!!!!!!!!!!!!!!!! Interrupted: 26 errors during collection !!!!!!!!!!!!!!!!!!!\n"
        "4 warnings, 26 errors in 10.20s\n"
    )
    truncated_text = (
        "FAIL: 0/1 commands passed\n"
        "=========================== short test summary info ===========================\n"
        "ERROR tests/integration/test_api_chain.py\n"
        "4 warnings, 26 errors in 10.20s\n"
    )
    report = Artifact(
        id="614f9eb2-0000-0000-0000-000000000000",
        version="1",
        name="Test report",
        type="TEST_REPORT",
        created_by="agent-test",
        created_at=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        content={
            "format": "json",
            "report": {
                "commands": [
                    {
                        "argv": ["python", "-m", "pytest", "-q"],
                        "exitCode": 2,
                        "stdout": stdout,
                        "stderr": "",
                        "durationMs": 15669,
                    }
                ],
                "relabels": [],
                "verdict": "FAIL",
                "summary": "FAIL: 0/1 commands passed",
            },
            "text": truncated_text,
        },
    )
    is_env, reason, summary = classify_test_env_failure_details(report, None)
    assert is_env is True
    assert "fastapi" in reason
    assert summary is not None
    assert summary.kind == "missing_module"
    assert summary.missing_modules == ("fastapi",)
