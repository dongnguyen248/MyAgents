from __future__ import annotations

from datetime import UTC, datetime

from asf.contracts.models import PlatformError
from asf.integrations.teams.report_notifier import (
    build_teams_report_payload,
    build_teams_report_sections,
    send_teams_report,
)
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import RunState


def _make_run(*, stage: str = "COMPLETED", error: PlatformError | None = None) -> WorkflowExecution:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return WorkflowExecution(
        id="run-1",
        task_id="task-1",
        project_id="proj-1",
        state=RunState(stage=stage),
        definition={"id": "wf-1", "name": "Simple", "version": "1", "steps": []},
        branch_name="asf/task-1-run-1",
        target_branch="develop",
        ci_verified_commit_sha="a" * 40,
        pushed_commit_sha="b" * 40,
        integration_steps={
            "localTests": "PASSED",
            "pushWorkingBranch": "PASSED",
            "ciGate": "PASSED",
            "mergeTarget": "PASSED",
            "pushTarget": "PASSED",
        },
        errors=[error] if error is not None else [],
        started_at=now,
        updated_at=now,
    )


def test_build_teams_report_sections_includes_what_why_how_risk() -> None:
    run = _make_run()
    sections = build_teams_report_sections(run)
    assert set(sections.keys()) == {"What", "Why", "How", "Risk"}
    assert "asf/task-1-run-1 -> develop" in sections["What"]
    assert "aaaaaaaaaaaa" in sections["What"]
    assert "ciGate=PASSED" in sections["How"]


def test_teams_report_redacts_secrets_and_internal_paths() -> None:
    err = PlatformError(
        code="PUSH_TARGET_FAILED",
        message=(
            r"Failed at C:\Users\alice\repo with "
            "token=ghp_1234567890abcdef1234567890abcdef1234 and /home/alice/secret"
        ),
        category="INTEGRATION",
        retryable=False,
        timestamp=datetime(2026, 1, 1, tzinfo=UTC),
    )
    run = _make_run(stage="FAILED", error=err)
    sections = build_teams_report_sections(run)
    assert r"C:\Users\alice\repo" not in sections["Why"]
    assert "/home/alice/secret" not in sections["Why"]
    assert "ghp_1234567890abcdef1234567890abcdef1234" not in sections["Why"]
    assert "[PATH]" in sections["Why"]


def test_send_teams_report_validates_https_and_handles_failures() -> None:
    run = _make_run()
    assert send_teams_report(run, webhook_url=None) is False
    assert send_teams_report(run, webhook_url="http://insecure.example/hook") is False

    seen: list[tuple[str, dict[str, object]]] = []

    def _ok(url: str, payload: dict[str, object]) -> None:
        seen.append((url, payload))

    assert send_teams_report(run, webhook_url="https://teams.example/hook", transport=_ok) is True
    assert len(seen) == 1
    assert seen[0][1] == build_teams_report_payload(run)

    def _boom(_url: str, _payload: dict[str, object]) -> None:
        raise RuntimeError("network down")

    assert (
        send_teams_report(run, webhook_url="https://teams.example/hook", transport=_boom) is False
    )
