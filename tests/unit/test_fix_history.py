from __future__ import annotations

from datetime import UTC, datetime

import pytest

from asf.contracts.models import AgentRequest, Artifact

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_FAKE_SECRET = "ghp_123456789012345678901234567890123456"


def test_summarize_attempt_deterministic_with_location_and_redaction() -> None:
    from asf.agents.fix.history import FixAttemptRecord, summarize_attempt

    rec = FixAttemptRecord(
        attempt=1,
        modified_files=("src/a.py",),
        failure_kind="test_failure",
        primary_error=f"AssertionError leaked {_FAKE_SECRET}",
        error_location=("src/a.py", 42),
        error_signature="sig-1",
        repeated=False,
    )
    summary = summarize_attempt(rec)
    assert "Attempt 1" in summary
    assert "src/a.py" in summary
    assert "src/a.py:42" in summary
    assert "test_failure" in summary
    assert _FAKE_SECRET not in summary
    assert len(summary.splitlines()) <= 2


def test_summarize_attempt_truncates_many_files_and_flags_repeated_error() -> None:
    from asf.agents.fix.history import FixAttemptRecord, summarize_attempt

    rec = FixAttemptRecord(
        attempt=2,
        modified_files=tuple(f"src/f{i}.py" for i in range(8)),
        failure_kind="static_gate",
        primary_error="F401 unused import",
        error_location=("src/f0.py", 3),
        error_signature="sig-1",
        repeated=True,
    )
    summary = summarize_attempt(rec)
    assert "more" in summary
    lowered = summary.lower()
    assert "repeat" in lowered or "ineffective" in lowered


def test_compact_history_drops_oldest_under_max_chars_with_omission_note() -> None:
    from asf.agents.fix.history import FixAttemptRecord, compact_history

    records = [
        FixAttemptRecord(
            attempt=i,
            modified_files=(f"src/mod_{i}.py",),
            failure_kind="test_failure",
            primary_error=f"AssertionError in test_case_{i} " + ("x" * 30),
            error_location=(f"src/mod_{i}.py", i * 10),
        )
        for i in range(1, 6)
    ]
    compacted = compact_history(records, max_chars=260)
    joined = "\n".join(compacted)
    assert len(joined) <= 260
    assert "omitted" in compacted[0].lower()
    assert "Attempt 5" in compacted[-1]
    assert "Attempt 1" not in joined


@pytest.mark.parametrize(
    ("source_kind", "payload", "expected_loc"),
    [
        (
            "pytest",
            'File "src/a.py", line 42, in test_foo\n    assert x == 1\n',
            ("src/a.py", 42),
        ),
        (
            "ruff",
            "src/b.py:12:5: F401 `os` imported but unused\n",
            ("src/b.py", 12),
        ),
        (
            "mypy",
            "src/c.py:7: error: Incompatible types [assignment]\n",
            ("src/c.py", 7),
        ),
        (
            "syntax",
            "src/d.py",
            ("src/d.py", 3),
        ),
    ],
    ids=["pytest-traceback", "ruff-concise", "mypy-error", "syntax-diagnostic"],
)
def test_extract_error_locations_from_pytest_ruff_mypy_and_syntax_gate(
    source_kind: str,
    payload: str,
    expected_loc: tuple[str, int],
) -> None:
    from asf.agents.fix.history import extract_error_locations

    artifacts: list[Artifact] = []
    prev_err: str | None = None
    if source_kind == "pytest":
        artifacts.append(
            Artifact(
                id="rep-1",
                type="TEST_REPORT",
                name="TEST_REPORT.json",
                version="1",
                content={
                    "report": {
                        "verdict": "FAIL",
                        "commands": [
                            {"argv": ["pytest"], "exitCode": 1, "stdout": "", "stderr": payload}
                        ],
                    }
                },
                created_by="agent-test",
                created_at=_NOW,
            )
        )
    elif source_kind in ("ruff", "mypy"):
        prev_err = payload
    else:
        artifacts.append(
            Artifact(
                id="code-1",
                type="CODE",
                name="CODE.json",
                version="1",
                content={
                    "changeset": {
                        "changes": [{"path": payload, "operation": "create", "content": "x\n"}]
                    }
                },
                created_by="agent-implement",
                created_at=_NOW,
                metadata={
                    "syntaxGate": {"diagnostics": [{"path": payload, "line": 3, "message": "err"}]}
                },
            )
        )
    locs = extract_error_locations(artifacts, prev_err)
    assert expected_loc in locs


def test_build_error_windows_renders_40_to_100_lines_clamps_short_and_redacts() -> None:
    from asf.agents.fix.history import build_error_windows

    long_content = "\n".join(f"line_{i} = {i}" for i in range(1, 121))
    short_content = "\n".join(f"short_{i}" for i in range(1, 11))
    secret_content = f"a = 1\nTOKEN = '{_FAKE_SECRET}'\nb = 2\n"
    windows = build_error_windows(
        locations=[
            ("src/long.py", 60),
            ("src/short.py", 99),
            ("src/sec.py", 2),
            ("../outside.py", 1),
            ("src/missing.py", 5),
        ],
        files={
            "src/long.py": long_content,
            "src/short.py": short_content,
            "src/sec.py": secret_content,
        },
    )
    assert "src/long.py:60" in windows
    long_win_lines = windows["src/long.py:60"].splitlines()
    assert 40 <= len(long_win_lines) <= 100
    assert any("060 | line_60 = 60" in ln for ln in long_win_lines)
    assert "src/short.py:99" in windows
    assert len(windows["src/short.py:99"].splitlines()) == 10
    assert _FAKE_SECRET not in windows["src/sec.py:2"]
    assert "../outside.py:1" not in windows
    assert "src/missing.py:5" not in windows


def _sample_fix_request() -> AgentRequest:
    return AgentRequest(
        request_id="req-fix-1",
        task_id="T1",
        workflow_id="wf-1",
        project_id="p1",
        agent_id="agent-fix",
        input={"taskItemId": "T1", "ref": "main"},
        artifacts=[],
        context={"project": {"name": "P1"}},
    )


def test_fix_prompts_renders_compacted_history_and_separate_numbered_error_context() -> None:
    import json

    from asf.agents._shared.codegen import FixContext
    from asf.agents.fix.prompts import FixMessageOptions, FixPrompts, build_fix_messages
    from asf.tools.changeset import ChangeSet, FileChange

    ctx = FixContext(
        task_id="T1",
        spec_summary="spec",
        plan_summary="plan",
        task_summary="task",
        expected_files=("src/a.py",),
        existing_files={"src/a.py": "def add(a, b):\n    return a - b\n"},
        review_findings=({"path": "src/a.py", "line": 2, "description": "wrong op"},),
        previous_changeset=ChangeSet(
            changes=[FileChange(path="src/a.py", operation="modify", content="x\n")]
        ),
        attempt_history=(
            "Attempt 1: modified [src/a.py] -> FAILED test_add (AssertionError at src/a.py:2)",
            "Attempt 2: modified [src/a.py] -> FAILED test_add (AssertionError at src/a.py:2)",
        ),
        error_windows={"src/a.py:2": "001 | def add(a, b):\n002 |     return a - b"},
    )
    req = _sample_fix_request()
    messages = build_fix_messages(
        FixPrompts("Fix code"),
        req,
        ctx,
        FixMessageOptions(edit_format="blocks"),
    )
    payload = json.loads(messages[1].content)
    assert len(payload["attemptHistory"]) == 2
    assert payload["errorContext"]["label"] == "Error context (read-only, numbered)"
    assert "002 |     return a - b" in payload["errorContext"]["windows"]["src/a.py:2"]
    assert "002 | " not in payload["baseFiles"]["src/a.py"]
    assert "line-number" in payload["formatInstructions"].lower()


def test_parse_edit_blocks_round_trip_with_numbered_error_context_in_prompt() -> None:
    import json

    from asf.agents._shared.codegen import FixContext
    from asf.agents.fix.prompts import FixMessageOptions, FixPrompts, build_fix_messages
    from asf.tools.edit_blocks import parse_edit_blocks

    raw_code = "def add(a, b):\n    return a - b\n"
    ctx = FixContext(
        task_id="T1",
        spec_summary="spec",
        plan_summary="plan",
        task_summary="task",
        expected_files=("src/a.py",),
        existing_files={"src/a.py": raw_code},
        review_findings=(),
        previous_changeset=None,
        error_windows={"src/a.py:2": "001 | def add(a, b):\n002 |     return a - b"},
    )
    req = _sample_fix_request()
    messages = build_fix_messages(
        FixPrompts("Fix code"),
        req,
        ctx,
        FixMessageOptions(edit_format="blocks"),
    )
    payload = json.loads(messages[1].content)
    assert "001 | " in payload["errorContext"]["windows"]["src/a.py:2"]
    simulated_reply = (
        "FILE: src/a.py\n"
        "<<<<<<< SEARCH\n"
        "def add(a, b):\n"
        "    return a - b\n"
        "=======\n"
        "def add(a, b):\n"
        "    return a + b\n"
        ">>>>>>> REPLACE\n"
    )
    cs = parse_edit_blocks(simulated_reply, existing_files={"src/a.py": raw_code})
    assert cs.changes[0].content == "def add(a, b):\n    return a + b\n"
