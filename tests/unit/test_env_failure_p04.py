from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from asf.contracts.models import Artifact
from asf.orchestrator.fix_diagnostics import classify_test_env_failure

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "pytest_collection_missing_fastapi.txt"


def _report_with_output(output: str, *, exit_code: int = 2) -> Artifact:
    return Artifact(
        id="rep-1",
        type="TEST_REPORT",
        name="test-report",
        version="1",
        created_by="agent-test",
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
        content={
            "report": {
                "verdict": "FAIL",
                "commands": [
                    {
                        "argv": ["python", "-m", "pytest", "-q"],
                        "exitCode": exit_code,
                        "stdout": output,
                        "stderr": "",
                    }
                ],
            }
        },
    )


def test_env_failure_message_surfaces_missing_modules_and_strips_warnings() -> None:
    raw_output = FIXTURE.read_text(encoding="utf-8")
    is_env, msg = classify_test_env_failure(_report_with_output(raw_output), None)
    assert is_env is True
    assert "fastapi" in msg
    assert "httpx" in msg
    assert "init constructor" not in msg
    assert "ERROR tests/" not in msg


def test_summarize_env_failure_extracts_missing_modules_and_kind() -> None:
    from asf.orchestrator.env_failure import summarize_env_failure

    raw_output = FIXTURE.read_text(encoding="utf-8")
    summary = summarize_env_failure(raw_output, interpreter="/usr/bin/python3")
    assert summary.kind == "missing_module"
    assert summary.missing_modules == ("fastapi", "httpx")
    assert summary.failing_targets_count == 4
    assert "/usr/bin/python3" in summary.hint


def test_classify_detects_import_error_version_mismatch_and_missing_pytest() -> None:
    for err in (
        "ImportError: cannot import name 'Foo' from 'bar'",
        "C:\\Python312\\python.exe: No module named pytest",
    ):
        is_env, msg = classify_test_env_failure(_report_with_output(err, exit_code=1), None)
        assert is_env is True
        assert msg


def test_classification_uses_captured_interpreter_and_modules() -> None:
    report = _report_with_output("ERROR tests/example.py")
    command = report.content["report"]["commands"][0]
    command.update(
        interpreter="C:\\venv\\python.exe",
        interpreterSource="sandboxPython",
        missingModules=["fastapi", "httpx"],
    )
    is_env, message = classify_test_env_failure(report, None)
    assert is_env
    assert "fastapi, httpx" in message
    assert "C:\\venv\\python.exe (sandboxPython)" in message
    assert "ERROR tests/" not in message
