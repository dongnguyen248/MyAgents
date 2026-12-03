from __future__ import annotations

from datetime import UTC, datetime

from asf.orchestrator.ci_failure import (
    CiContextFacts,
    build_ci_report_artifact,
    classify_ci_failure,
)


def test_classify_ci_failure_github_and_gitlab_rules() -> None:
    infra = classify_ci_failure(
        [{"name": "test", "logTail": "##[error]Runner system failure: lost communication"}]
    )
    assert infra.classification == "INFRA"

    timeout_res = classify_ci_failure([], CiContextFacts(gate_code="CI_TIMEOUT"))
    assert timeout_res.classification == "INFRA"

    env_res = classify_ci_failure(
        [{"name": "pytest", "logTail": "ModuleNotFoundError: No module named 'pymysql'"}]
    )
    assert env_res.classification == "ENV"

    cfg_res = classify_ci_failure(
        [{"name": "lint", "logTail": "Error: .gitlab-ci.yml syntax error at line 14"}]
    )
    assert cfg_res.classification == "CONFIG"

    code_res = classify_ci_failure(
        [{"name": "unit", "logTail": "FAILED src/asf/foo.py::test_x - AssertionError"}],
        CiContextFacts(changed_paths=("src/asf/foo.py",)),
    )
    assert code_res.classification == "CODE"

    unknown_res = classify_ci_failure(
        [{"name": "other", "logTail": "FAILED src/unrelated/bar.py::test_y - AssertionError"}],
        CiContextFacts(changed_paths=("src/asf/foo.py",)),
    )
    assert unknown_res.classification == "UNKNOWN"

    flaky_res = classify_ci_failure(
        [{"name": "other", "logTail": "FAILED src/unrelated/bar.py::test_y - AssertionError"}],
        CiContextFacts(changed_paths=("src/asf/foo.py",), previously_passed=True),
    )
    assert flaky_res.classification == "FLAKY"


def test_build_ci_report_artifact_wraps_untrusted_log_and_redacts() -> None:
    secret = "ghp_" + "9" * 36
    art = build_ci_report_artifact(
        artifact_id="ci-1",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        payload={
            "commitSha": "abcdef1234567890",
            "pipelineUrl": "https://github.com/o/r/actions/runs/1",
            "checks": [{"name": "ci", "status": "FAIL", "url": ""}],
            "failedJobs": [],
            "classification": "CODE",
            "evidence": [f"FAILED tests/test_a.py tok={secret}"],
            "logsUnavailable": False,
            "failureSignature": "deadbeef1234",
        },
    )
    assert art.type == "CI_REPORT"
    assert "9" * 36 not in art.content["report"]["evidence"][0]
    assert "<untrusted_ci_log>" in art.content["text"]
