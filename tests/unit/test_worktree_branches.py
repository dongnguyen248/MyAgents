"""Tests for shared run branch naming, legacy fallback, collision & divergence (T011)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from asf.contracts.models import AgentRequest, Artifact
from asf.integrations.hosting.actions import build_hosting_actions
from asf.integrations.hosting.ports import ChangeRequestRef, PipelineRef, PushResult
from asf.tools.worktree_retention import branch_for_run

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
SHA1 = "a" * 40
SHA2 = "b" * 40
BASE_SHA = "c" * 40
PROFILES = {"proj": {"repository": {"provider": "gitlab", "url": "https://gitlab.com/g/proj"}}}


def test_branch_for_run_sanitizes_and_caps_at_120_chars() -> None:
    assert branch_for_run("Task #1 / Foo", "run-abc") == "asf/task-1-foo-run-abc"
    long_task = "x" * 200
    branch = branch_for_run(long_task, "run-123")
    assert branch.startswith("asf/")
    assert branch.endswith("-run-123")
    assert len(branch) <= 120


def test_legacy_run_without_branch_name_falls_back_to_branch_for_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asf.integrations.hosting.provider_source as ps

    seen_branches: list[str] = []

    class _Provider:
        def push_changeset(
            self, *, branch: str, base_branch: str, changes: Any, message: str
        ) -> Any:
            seen_branches.append(branch)
            return PushResult(branch=branch, commit_sha=SHA1)

        def remote_branch_head(self, *, branch: str) -> str | None:
            return BASE_SHA if branch == "main" else None

        def open_change_request(
            self, *, branch: str, base_branch: str, title: str, description: str
        ) -> ChangeRequestRef:
            return ChangeRequestRef("1", "https://mr/1", "open", branch)

        def pipeline_status(self, *, branch: str, commit_sha: str | None = None) -> PipelineRef:
            return PipelineRef("1", "PASS", "https://ci/1")

    monkeypatch.setattr(ps, "build_provider", lambda *a, **kw: _Provider())
    actions = build_hosting_actions(profiles=lambda pid: PROFILES.get(pid), clock=lambda: T0)
    req = AgentRequest(
        request_id="req-1",
        task_id="legacy-task",
        project_id="proj",
        workflow_id="wf",
        agent_id="action:run-pipeline",
        artifacts=[
            Artifact(
                id="c1",
                type="CODE",
                name="CODE.json",
                version="1",
                content={
                    "format": "json",
                    "changeSet": {
                        "changes": [{"path": "a.py", "operation": "create", "content": "x=1\n"}]
                    },
                },
                created_by="agent-implement",
                created_at=T0,
                metadata={"baseRef": "main"},
            )
        ],
        metadata={"attempt": 1, "runId": "run-1", "stepId": "ci"},
    )
    res = actions["run-pipeline"](req)
    assert res.status == "SUCCESS"
    assert seen_branches == ["asf/legacy-task"]


def test_remote_collision_and_base_divergence_fail_without_push(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asf.integrations.hosting.provider_source as ps

    push_calls = 0

    class _Provider:
        def __init__(self, heads: dict[str, str | None]) -> None:
            self._heads = heads

        def push_changeset(self, **kw: Any) -> PushResult:
            nonlocal push_calls
            push_calls += 1
            return PushResult(branch=kw["branch"], commit_sha=SHA1)

        def remote_branch_head(self, *, branch: str) -> str | None:
            return self._heads.get(branch)

        def open_change_request(self, **kw: Any) -> ChangeRequestRef:
            return ChangeRequestRef("1", "https://mr/1", "open", kw["branch"])

        def pipeline_status(self, **kw: Any) -> PipelineRef:
            return PipelineRef("1", "PASS", "https://ci/1")

    def _req(meta: dict[str, Any]) -> AgentRequest:
        return AgentRequest(
            request_id="req-1",
            task_id="t1",
            project_id="proj",
            workflow_id="wf",
            agent_id="action:run-pipeline",
            artifacts=[
                Artifact(
                    id="c1",
                    type="CODE",
                    name="CODE.json",
                    version="1",
                    content={
                        "format": "json",
                        "changeSet": {
                            "changes": [{"path": "a.py", "operation": "create", "content": "x=1\n"}]
                        },
                    },
                    created_by="agent-implement",
                    created_at=T0,
                    metadata={"baseRef": "main"},
                )
            ],
            metadata=meta,
        )

    # Unrelated branch collision on first push -> VALIDATION_FAILED, no push
    monkeypatch.setattr(
        ps,
        "build_provider",
        lambda *a, **kw: _Provider({"main": BASE_SHA, "asf/t1-r1": SHA2}),
    )
    actions = build_hosting_actions(profiles=lambda pid: PROFILES.get(pid), clock=lambda: T0)
    collision = actions["run-pipeline"](_req({"branchName": "asf/t1-r1"}))
    assert collision.status == "FAILED"
    assert collision.errors[0].code == "VALIDATION_FAILED"
    assert push_calls == 0

    # Base branch diverged on retry -> VALIDATION_FAILED
    monkeypatch.setattr(
        ps,
        "build_provider",
        lambda *a, **kw: _Provider({"main": "d" * 40, "asf/t1-r1": SHA1}),
    )
    diverged = actions["run-pipeline"](
        _req(
            {
                "branchName": "asf/t1-r1",
                "baseCommitSha": BASE_SHA,
                "lastPushedCommitSha": SHA1,
                "pushedCommits": [SHA1],
            }
        )
    )
    assert diverged.status == "FAILED"
    assert diverged.errors[0].code == "VALIDATION_FAILED"
    assert push_calls == 0
