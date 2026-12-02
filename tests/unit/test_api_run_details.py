"""Tests for WorkflowExecution.branch_name isolation & API run details (T011)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.service import FactoryService
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import RunState
from tests.unit.test_api_service import PROJECTS, FakeMetrics, build_engine

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
SHA1 = "a" * 40


def test_branch_name_ignores_caller_context_and_reuses_on_resume() -> None:
    engine = build_engine()
    run = engine.start(
        task_id="Task #9",
        project_id="proj-1",
        context={"branchName": "evil/override"},
    )
    assert run.branch_name is not None
    assert run.branch_name.startswith("asf/task-9-")
    assert run.branch_name != "evil/override"

    engine.fail_run(run.id, reason="fail for resume test")
    forked = engine.resume_failed(run.id)
    assert forked.id != run.id
    assert forked.branch_name == run.branch_name
    assert forked.pushed_commits == []
    assert forked.last_pushed_commit_sha is None


def test_api_run_details_exposes_branch_sha_and_change_request_url() -> None:
    engine = build_engine()
    service = FactoryService(engine, projects=PROJECTS, metrics=FakeMetrics())
    run = engine.start(task_id="task-1", project_id="proj-1")
    service.track(run.id)
    with engine._edit(run.id) as stored:
        stored.branch_name = "asf/task-1-r1"
        stored.last_pushed_commit_sha = SHA1
        stored.change_request = {"id": "7", "url": "https://gitlab.com/g/r/-/merge_requests/7"}

    view = service.get_workflow(run.id)
    assert view is not None
    assert view["branchName"] == "asf/task-1-r1"
    assert view["lastPushedCommitSha"] == SHA1
    assert view["changeRequestUrl"] == "https://gitlab.com/g/r/-/merge_requests/7"
    assert WorkflowExecution.model_fields["branch_name"].default is None
    assert RunState(stage="NEW", revisions={}).stage == "NEW"
