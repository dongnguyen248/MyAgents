from __future__ import annotations

import json

import pytest

from asf.orchestrator.static_gate import (
    StaticCheckSpec,
    StaticViolation,
    build_static_review_artifact,
)
from asf.orchestrator.static_gate_parser import (
    base_ref_cache_key,
    classify_and_parse_output,
    filter_pre_existing_violations,
)
from asf.tools.ports import CommandResult, CommandSpec

_RUFF_JSON_SAMPLE = json.dumps(
    [
        {
            "cell": None,
            "code": "F401",
            "end_location": {"column": 25, "row": 3},
            "filename": "src/a.py",
            "location": {"column": 21, "row": 3},
            "message": "`pathlib.Path` imported but unused",
        }
    ]
)


@pytest.mark.parametrize(
    (
        "tool_name",
        "exit_code",
        "timed_out",
        "violation_codes",
        "stdout",
        "expected_status",
        "expected_code",
    ),
    [
        ("ruff", 0, False, (1,), "", "passed", None),
        (
            "ruff",
            1,
            False,
            (1,),
            "src/a.py:3:5: F401 [*] `os` imported but unused\n",
            "violations",
            "F401",
        ),
        ("ruff", 1, False, (1,), _RUFF_JSON_SAMPLE, "violations", "F401"),
        (
            "mypy",
            1,
            False,
            (1,),
            "src/a.py:12:4: error: Incompatible types in assignment [assignment]\n",
            "violations",
            "assignment",
        ),
        (
            "tsc",
            1,
            False,
            (1, 2),
            "src/index.ts(7,1): error TS2532: Object is possibly 'undefined'.\n",
            "violations",
            "TS2532",
        ),
        (
            "tsc",
            2,
            False,
            (1, 2),
            "src/index.ts(9,3): error TS2322: Type 'string' is not assignable to type 'number'.\n",
            "violations",
            "TS2322",
        ),
        (
            "generic",
            1,
            False,
            (1,),
            "src/mod.py:8:2: E999 custom lint issue\n",
            "violations",
            "E999",
        ),
        (
            "ruff",
            1,
            False,
            (1,),
            "unstructured failure line without path or line\n",
            "violations",
            "",
        ),
        (
            "tsc",
            3,
            False,
            (1, 2),
            "error TS5023: Unknown compiler option.\n",
            "infra_failure",
            None,
        ),
        ("ruff", -1, True, (1,), "", "timeout", None),
    ],
    ids=[
        "exit-0-passed",
        "ruff-concise",
        "ruff-json",
        "mypy-error",
        "tsc-exit-1",
        "tsc-exit-2",
        "generic-path-line-col",
        "violation-exit-unparseable-tail",
        "other-nonzero-infra",
        "timed-out",
    ],
)
def test_classify_and_parse_tool_outputs(
    tool_name: str,
    exit_code: int,
    timed_out: bool,
    violation_codes: tuple[int, ...],
    stdout: str,
    expected_status: str,
    expected_code: str | None,
) -> None:
    spec = StaticCheckSpec(
        name=tool_name,
        command=CommandSpec(argv=(tool_name,)),
        violation_exit_codes=violation_codes,
    )
    cmd_res = CommandResult(
        exit_code=exit_code,
        stdout=stdout,
        stderr="",
        duration_ms=12,
        timed_out=timed_out,
    )
    outcome = classify_and_parse_output(spec, cmd_res)
    assert outcome.status == expected_status
    if expected_status == "violations":
        assert len(outcome.violations) == 1
        assert outcome.violations[0].code == expected_code
        if expected_code == "":
            assert outcome.violations[0].path is None
            assert outcome.violations[0].line is None
            assert outcome.tail
        else:
            assert outcome.violations[0].path is not None
            assert outcome.violations[0].line is not None
    else:
        assert outcome.violations == ()


@pytest.mark.parametrize(
    ("stdout", "expected_path", "expected_code", "expected_line"),
    [
        (
            json.dumps(
                [
                    {
                        "filename": "src/a.py",
                        "code": "F401",
                        "location": None,
                        "message": "unused import",
                    }
                ]
            ),
            "src/a.py",
            "F401",
            None,
        ),
        (
            json.dumps(
                [
                    {
                        "code": "F401",
                        "location": {"row": 1, "column": 1},
                        "message": "unused import",
                    }
                ]
            ),
            None,
            "",
            None,
        ),
        (
            json.dumps(
                [
                    {
                        "filename": "src/a.py",
                        "code": "F401",
                        "location": {"row": "3", "column": True},
                        "message": "unused import",
                    }
                ]
            ),
            "src/a.py",
            "F401",
            None,
        ),
        (
            json.dumps({"error": "unexpected object"}),
            None,
            "",
            None,
        ),
        (
            '[{"filename": "src/a.py", "code":',
            None,
            "",
            None,
        ),
    ],
    ids=[
        "location-null",
        "missing-filename",
        "non-int-row-col",
        "json-not-list",
        "broken-json",
    ],
)
def test_ruff_json_malformed_or_incomplete_items_never_crash(
    stdout: str,
    expected_path: str | None,
    expected_code: str,
    expected_line: int | None,
) -> None:
    spec = StaticCheckSpec(name="ruff", command=CommandSpec(argv=("ruff",)))
    cmd_res = CommandResult(exit_code=1, stdout=stdout, stderr="", duration_ms=5)
    outcome = classify_and_parse_output(spec, cmd_res)
    assert outcome.status == "violations"
    assert len(outcome.violations) == 1
    violation = outcome.violations[0]
    assert violation.path == expected_path
    assert violation.code == expected_code
    assert violation.line == expected_line
    assert violation.column is None
    assert outcome.tail


def test_pre_existing_violations_on_base_ref_ignored() -> None:
    base_files = {"src/a.py": "import os\nx = 1\n"}
    post_files = {"src/a.py": "# comment\n# comment\nimport os\nx = 1\n"}
    base_v = StaticViolation("ruff", "src/a.py", 1, 1, "F401", "`os` imported but unused")
    post_v = StaticViolation("ruff", "src/a.py", 3, 1, "F401", "`os` imported but unused")
    filtered = filter_pre_existing_violations(
        post_violations=(post_v,),
        base_violations=(base_v,),
        post_files=post_files,
        base_files=base_files,
    )
    assert filtered == ()


def test_one_new_violation_added_only_returns_new_finding() -> None:
    base_files = {"src/a.py": "import os\nx = 1\n"}
    post_files = {"src/a.py": "import os\nimport sys\nx = 1\n"}
    base_v = StaticViolation("ruff", "src/a.py", 1, 1, "F401", "`os` imported but unused")
    post_old = StaticViolation("ruff", "src/a.py", 1, 1, "F401", "`os` imported but unused")
    post_new = StaticViolation("ruff", "src/a.py", 2, 1, "F401", "`sys` imported but unused")
    filtered = filter_pre_existing_violations(
        post_violations=(post_old, post_new),
        base_violations=(base_v,),
        post_files=post_files,
        base_files=base_files,
    )
    assert filtered == (post_new,)


def test_base_ref_cache_key_isolated_across_refs() -> None:
    content = "x = 1\n"
    k_main_1 = base_ref_cache_key("main", content, "ruff")
    k_main_2 = base_ref_cache_key("main", content, "ruff")
    k_feat = base_ref_cache_key("feature-x", content, "ruff")
    assert k_main_1 == k_main_2
    assert k_main_1 != k_feat


def test_build_static_review_artifact_caps_20_and_4000_chars() -> None:
    violations = tuple(
        StaticViolation("ruff", "src/a.py", i + 1, 1, "F401", "x" * 250) for i in range(25)
    )
    artifact = build_static_review_artifact(
        violations=violations,
        post_files={"src/a.py": "\n".join("import os" for _ in range(30))},
        link_metadata={
            "codeArtifactId": "code-1",
            "codeVersion": "1",
            "taskItemId": "T1",
            "baseRef": "main",
        },
        artifact_id="rev-static-1",
    )
    review = artifact.content["review"]
    assert artifact.created_by == "static-gate"
    assert review["verdict"] == "CHANGES_REQUESTED"
    findings = review["findings"]
    assert len(findings) <= 20
    rendered_len = sum(len(f["description"]) + len(f.get("suggestion") or "") for f in findings)
    assert rendered_len <= 4000
    assert "other violations omitted" in artifact.content["text"]


def test_build_static_review_artifact_includes_numbered_line_window() -> None:
    v = StaticViolation("ruff", "src/a.py", 2, 1, "F401", "`sys` imported but unused")
    artifact = build_static_review_artifact(
        violations=(v,),
        post_files={"src/a.py": "x = 1\nimport sys\ny = 2\n"},
        link_metadata={
            "codeArtifactId": "code-1",
            "codeVersion": "1",
            "taskItemId": "T1",
            "baseRef": "main",
        },
        artifact_id="rev-static-2",
    )
    finding = artifact.content["review"]["findings"][0]
    assert finding["path"] == "src/a.py"
    assert finding["line"] == 2
    assert "002 | import sys" in (finding.get("suggestion") or "")
