from __future__ import annotations

from pathlib import Path

from asf.integrations.teams.report_notifier import send_teams_report
from asf.orchestrator.ci_push_state import IntegrationContext, run_traceability_fields
from tests.integration.test_branch_ci_merge_flow import (
    _git,
    _init_repo,
    _make_orchestrator,
    _Provider,
)


def test_teams_success_keeps_completed_status(tmp_path: Path) -> None:
    origin, repo, wt = _init_repo(tmp_path)
    orch = _make_orchestrator(wt)
    sent_payloads: list[dict[str, object]] = []
    orch.configure_integration(
        resolver=lambda _run: IntegrationContext(
            repo_path=repo,
            worktree_path=wt,
            provider=_Provider(status="PASS"),
            required_checks=("ci/test",),
            ci_timeout_seconds=10,
            poll_interval_seconds=0.01,
        ),
        teams_reporter=lambda run: send_teams_report(
            run,
            webhook_url="https://teams.example/webhook",
            transport=lambda _u, p: sent_payloads.append(p),
        ),
    )
    created = orch.start(
        task_id="task-1",
        project_id="proj-1",
        context={"targetBranch": "develop"},
    )
    final = orch.tick(created.id)
    assert final.state.stage == "COMPLETED"
    assert final.teams_report_status == "SENT"
    assert len(sent_payloads) == 1
    assert _git(origin, "rev-parse", "refs/heads/develop") == final.pushed_commit_sha


def test_teams_failure_after_merge_and_push_marks_completed_with_warnings(tmp_path: Path) -> None:
    origin, repo, wt = _init_repo(tmp_path)
    orch = _make_orchestrator(wt)

    def _fail_transport(_url: str, _payload: dict[str, object]) -> None:
        raise RuntimeError("teams 502")

    orch.configure_integration(
        resolver=lambda _run: IntegrationContext(
            repo_path=repo,
            worktree_path=wt,
            provider=_Provider(status="PASS"),
            required_checks=("ci/test",),
            ci_timeout_seconds=10,
            poll_interval_seconds=0.01,
        ),
        teams_reporter=lambda run: send_teams_report(
            run,
            webhook_url="https://teams.example/webhook",
            transport=_fail_transport,
        ),
    )
    created = orch.start(
        task_id="task-1",
        project_id="proj-1",
        context={"targetBranch": "develop"},
    )
    final = orch.tick(created.id)
    assert final.state.stage == "COMPLETED_WITH_WARNINGS"
    assert final.teams_report_status == "FAILED"
    assert final.integration_steps["mergeTarget"] == "PASSED"
    assert final.integration_steps["pushTarget"] == "PASSED"
    assert _git(origin, "rev-parse", "refs/heads/develop") == final.pushed_commit_sha
    assert run_traceability_fields(final)["teamsReportStatus"] == "FAILED"


def test_teams_report_sent_on_failed_run(tmp_path: Path) -> None:
    _, repo, wt = _init_repo(tmp_path)
    orch = _make_orchestrator(wt)
    sent_payloads: list[dict[str, object]] = []
    orch.configure_integration(
        resolver=lambda _run: IntegrationContext(
            repo_path=repo,
            worktree_path=wt,
            provider=_Provider(status="FAIL"),
            required_checks=("ci/test",),
            ci_timeout_seconds=10,
            poll_interval_seconds=0.01,
        ),
        teams_reporter=lambda run: send_teams_report(
            run,
            webhook_url="https://teams.example/webhook",
            transport=lambda _u, p: sent_payloads.append(p),
        ),
    )
    created = orch.start(
        task_id="task-1",
        project_id="proj-1",
        context={"targetBranch": "develop"},
    )
    final = orch.tick(created.id)
    assert final.state.stage == "FAILED"
    assert final.teams_report_status == "SENT"
    assert len(sent_payloads) == 1
