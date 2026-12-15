from __future__ import annotations

from datetime import UTC, datetime

from asf.contracts.models import Artifact
from asf.orchestrator.failure_fingerprint import failure_fingerprint


def _report(commands: list[dict[str, object]], summary: str = "failed") -> Artifact:
    return Artifact(
        id="rep-1",
        type="TEST_REPORT",
        name="TEST_REPORT.md",
        version="1",
        created_by="agent-test",
        created_at=datetime(2026, 12, 10, tzinfo=UTC),
        content={"report": {"summary": summary, "commands": commands}},
    )


def test_pytest_fingerprint_ignores_timestamps_paths_uuids_lines_ansi() -> None:
    out1 = (
        "\x1b[31mFAILED\x1b[0m tests/unit/test_a.py::test_one - AssertionError\n"
        '  File "E:\\worktrees\\run-12345678-1234-1234-1234-1234567890ab\\src\\a.py", line 42\n'
        "2026-12-10 10:00:01,123 in 0.52s\n"
        "1 failed, 5 passed in 0.52s"
    )
    out2 = (
        "FAILED tests/unit/test_a.py::test_one - AssertionError\n"
        '  File "/tmp/abcdef12-3456-7890-abcd-ef1234567890/src/a.py", line 99\n'
        "2026-12-10 11:22:33,999 in 1.99s\n"
        "1 failed, 5 passed in 1.99s"
    )
    fp1 = failure_fingerprint(
        _report([{"argv": ["python", "-m", "pytest"], "exitCode": 1, "stdout": out1}])
    )
    fp2 = failure_fingerprint(
        _report([{"argv": ["python", "-m", "pytest"], "exitCode": 1, "stdout": out2}])
    )
    assert fp1.fingerprint == fp2.fingerprint
    assert fp1.passed_count == 5
    assert fp1.failed_count == 1
    assert fp1.failing_tests == ("tests/unit/test_a.py::test_one",)
    assert fp1.failure_stage == "unit_assertion"


def test_node_test_vitest_tsc_eslint_and_fallback() -> None:
    node_out = "not ok 1 - paginates tasks\n# pass 12\n# fail 1\n"
    fp_node = failure_fingerprint(
        _report([{"argv": ["node", "--test"], "exitCode": 1, "stdout": node_out}])
    )
    assert fp_node.runner == "node_test"
    assert fp_node.passed_count == 12 and fp_node.failed_count == 1

    tsc_out = "src/App.tsx(12,5): error TS2322: Type 'string' is not assignable to type 'number'.\n"
    fp_tsc = failure_fingerprint(
        _report([{"argv": ["npm", "run", "typecheck"], "exitCode": 2, "stdout": tsc_out}])
    )
    assert fp_tsc.runner == "tsc"
    assert fp_tsc.failure_stage == "lint_or_type"
    assert fp_tsc.failed_count == 1

    eslint_out = "src/App.tsx\n  10:3  error  Unexpected any  @typescript-eslint/no-explicit-any\n"
    fp_lint = failure_fingerprint(
        _report([{"argv": ["npm", "run", "lint"], "exitCode": 1, "stdout": eslint_out}])
    )
    assert fp_lint.runner == "eslint"
    assert fp_lint.failure_stage == "lint_or_type"

    vitest_out = "FAIL src/App.test.tsx > renders\nTests: 1 failed, 4 passed, 5 total\n"
    fp_vitest = failure_fingerprint(
        _report([{"argv": ["npx", "vitest", "run"], "exitCode": 1, "stdout": vitest_out}])
    )
    assert fp_vitest.runner == "vitest"
    assert fp_vitest.failed_count == 1 and fp_vitest.passed_count == 4

    fp_unknown = failure_fingerprint(
        _report([{"argv": ["cargo", "test"], "exitCode": 101, "stdout": "boom"}])
    )
    assert fp_unknown.is_fallback is True
    assert fp_unknown.failed_count is None
