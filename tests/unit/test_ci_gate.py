"""Tests for CI gate (SHA matching, 120s grace, PIPELINE_UNKNOWN -> CI_ESCALATED)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest

from asf.agents.base import AgentRuntime
from asf.approval.models import ApprovalPolicy
from asf.approval.service import ApprovalService
from asf.contracts.models import AgentMetadata, AgentRequest, Artifact
from asf.integrations.hosting.actions import build_hosting_actions
from asf.integrations.hosting.ci_gate import evaluate_pipeline_gate
from asf.integrations.hosting.ports import ChangeRequestRef, HostingError, PipelineRef, PushResult
from asf.models.fake import ScriptedModelGateway
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.ci_escalation import CI_ESCALATED_STAGE
from asf.storage.memory import InMemoryApprovalRepository
from asf.workflow.loader import load_workflow
from tests.unit.test_agent_base import DummyAgent

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
SHA1 = "a" * 40
SHA2 = "b" * 40
FAKE_TOKEN = "glpat-secret-token-value-123456"
PROFILES = {"proj": {"repository": {"provider": "gitlab", "url": "https://gitlab.com/g/proj"}}}


class _Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now = self.now + timedelta(seconds=seconds)


class _FakeProvider:
    def __init__(self) -> None:
        self.push_calls = 0
        self.open_calls = 0
        self.head_calls = 0
        self.pipeline_calls: list[tuple[str, str | None]] = []
        self.remote_head: str | None = None
        self.push_sha = SHA1
        self.pipeline: PipelineRef | None = PipelineRef("9", "PASS", "https://ci/9")
        self.open_error: HostingError | None = None
        self.pipeline_error: HostingError | None = None

    def verify_access(self, *, local_repo: Any = None) -> None:
        return None

    def push_changeset(self, *, branch: str, base_branch: str, changes: Any, message: str) -> Any:
        self.push_calls += 1
        self.remote_head = self.push_sha
        return PushResult(branch=branch, commit_sha=self.push_sha)

    def remote_branch_head(self, *, branch: str) -> str | None:
        self.head_calls += 1
        return self.remote_head

    def open_change_request(
        self, *, branch: str, base_branch: str, title: str, description: str
    ) -> ChangeRequestRef:
        self.open_calls += 1
        if self.open_error is not None:
            raise self.open_error
        return ChangeRequestRef("4", "https://mr/4", "open", branch)

    def change_request(self, *, branch: str) -> ChangeRequestRef | None:
        return None

    def pipeline_status(self, *, branch: str, commit_sha: str | None = None) -> PipelineRef | None:
        self.pipeline_calls.append((branch, commit_sha))
        if self.pipeline_error is not None:
            raise self.pipeline_error
        return self.pipeline


def _code_request(
    *,
    metadata: dict[str, Any] | None = None,
) -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        task_id="task-1",
        project_id="proj",
        workflow_id="software-development",
        agent_id="action:run-pipeline",
        context={"title": "Build"},
        artifacts=[
            Artifact(
                id="code-1",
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
        metadata=metadata or {"attempt": 1, "runId": "run-1", "stepId": "ci"},
    )


def _make_actions(provider: _FakeProvider, clk: _Clock) -> dict[str, Any]:
    import asf.integrations.hosting.actions as actions_mod

    orig = actions_mod.build_provider
    actions_mod.build_provider = lambda *a, **kw: provider  # type: ignore[assignment]
    try:
        return build_hosting_actions(profiles=lambda pid: PROFILES.get(pid), clock=clk)
    finally:
        actions_mod.build_provider = orig


def test_evaluate_pipeline_gate_routing_and_grace() -> None:
    req = _code_request()
    out: dict[str, Any] = {"hosting": "configured", "commit": SHA1}

    ok = evaluate_pipeline_gate(req, T0, dict(out), PipelineRef("1", "PASS", "https://ci/1"))
    assert ok.status == "SUCCESS"

    failed = evaluate_pipeline_gate(req, T0, dict(out), PipelineRef("2", "FAIL", "https://ci/2"))
    assert failed.status == "FAILED"
    assert failed.errors[0].code == "PIPELINE_FAILED"
    assert failed.errors[0].retryable is False

    running = evaluate_pipeline_gate(
        req, T0, dict(out), PipelineRef("3", "RUNNING", "https://ci/3")
    )
    assert running.errors[0].code == "PIPELINE_RUNNING"
    assert running.errors[0].retryable is True

    unknown = evaluate_pipeline_gate(
        req,
        T0,
        dict(out),
        PipelineRef("4", "UNKNOWN", f"https://ci/4?token={FAKE_TOKEN}"),
    )
    assert unknown.errors[0].code == "PIPELINE_UNKNOWN"
    assert unknown.errors[0].retryable is False
    assert unknown.errors[0].details["pipelineId"] == "4"
    assert FAKE_TOKEN not in unknown.errors[0].details["pipelineUrl"]

    pending = evaluate_pipeline_gate(
        _code_request(metadata={"pushedAt": T0.isoformat()}),
        T0 + timedelta(seconds=119),
        dict(out),
        None,
    )
    assert pending.errors[0].code == "PIPELINE_PENDING_CREATION"
    assert pending.errors[0].retryable is True

    no_ci = evaluate_pipeline_gate(
        _code_request(metadata={"pushedAt": T0.isoformat()}),
        T0 + timedelta(seconds=120),
        dict(out),
        None,
    )
    assert no_ci.status == "SUCCESS"
    assert "no CI configured" in str(no_ci.output)


def test_retry_after_pipeline_running_or_open_error_does_not_repush(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asf.integrations.hosting.provider_source as ps

    clk = _Clock(T0)
    provider = _FakeProvider()
    provider.open_error = HostingError(f"boom {FAKE_TOKEN}", status=503, retryable=True)
    monkeypatch.setattr(ps, "build_provider", lambda *a, **kw: provider)
    actions = build_hosting_actions(profiles=lambda pid: PROFILES.get(pid), clock=clk)

    r1 = actions["run-pipeline"](_code_request())
    assert r1.status == "FAILED"
    assert r1.errors[0].code == "HOSTING_ERROR"
    assert r1.output["commit"] == SHA1
    assert provider.push_calls == 1
    assert FAKE_TOKEN not in r1.errors[0].message

    provider.open_error = None
    provider.pipeline = PipelineRef("10", "PASS", "https://ci/10")
    r2 = actions["run-pipeline"](
        _code_request(metadata={"lastPushedCommitSha": SHA1, "pushedAt": T0.isoformat()})
    )
    assert r2.status == "SUCCESS"
    assert provider.push_calls == 1
    assert provider.head_calls == 4
    assert provider.pipeline_calls[-1] == ("asf/task-1", SHA1)


def test_remote_head_mismatch_and_invalid_push_sha_fail_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asf.integrations.hosting.provider_source as ps

    clk = _Clock(T0)
    provider = _FakeProvider()
    provider.remote_head = SHA2
    monkeypatch.setattr(ps, "build_provider", lambda *a, **kw: provider)
    actions = build_hosting_actions(profiles=lambda pid: PROFILES.get(pid), clock=clk)

    mismatch = actions["run-pipeline"](
        _code_request(metadata={"lastPushedCommitSha": SHA1, "pushedAt": T0.isoformat()})
    )
    assert mismatch.status == "FAILED"
    assert mismatch.errors[0].code == "VALIDATION_FAILED"
    assert mismatch.errors[0].retryable is False
    assert mismatch.errors[0].details == {"expectedSha": SHA1, "actualSha": SHA2}
    assert provider.push_calls == 0

    provider2 = _FakeProvider()
    provider2.push_sha = "not-a-sha"
    monkeypatch.setattr(ps, "build_provider", lambda *a, **kw: provider2)
    actions2 = build_hosting_actions(profiles=lambda pid: PROFILES.get(pid), clock=clk)
    bad_sha = actions2["run-pipeline"](_code_request())
    assert bad_sha.status == "FAILED"
    assert bad_sha.errors[0].code == "VALIDATION_FAILED"


def test_engine_grace_schedule_30_90_210_and_ci_escalated_resume(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from pathlib import Path

    import asf
    import asf.integrations.hosting.provider_source as ps

    caplog.set_level(logging.DEBUG)
    clk = _Clock(T0)
    provider = _FakeProvider()
    provider.pipeline = None
    monkeypatch.setattr(ps, "build_provider", lambda *a, **kw: provider)

    root = Path(asf.__file__).resolve().parents[2]
    full_def = load_workflow(root / "workflow-definitions" / "software-development.yaml")
    ci_step = next(s for s in full_def.steps if s.id == "ci")
    assert ci_step.retry_policy is not None
    assert "PIPELINE_PENDING_CREATION" in (ci_step.retry_policy.retry_on or [])
    impl_step = next(s for s in full_def.steps if s.id == "implement").model_copy(
        update={"consumes": []}
    )
    mini_def = full_def.model_copy(update={"steps": [impl_step, ci_step]})

    ids = count(1)
    runtime = AgentRuntime(
        models=ScriptedModelGateway([]), clock=clk, new_id=lambda: f"id-{next(ids)}"
    )
    registry = AgentRegistry()
    registry.register(
        DummyAgent(
            runtime,
            metadata=AgentMetadata(
                id="agent-implement", name="implement", type="implement", version="1", status="IDLE"
            ),
            run_behavior=lambda req: (
                {"summary": "ok"},
                [
                    Artifact(
                        id=f"art-{next(ids)}",
                        type="CODE",
                        name="CODE.json",
                        version="1",
                        content={
                            "format": "json",
                            "changeSet": {
                                "changes": [
                                    {"path": "a.py", "operation": "create", "content": "x=1\n"}
                                ]
                            },
                        },
                        created_by="agent-implement",
                        created_at=clk(),
                        metadata={"baseRef": "main"},
                    )
                ],
            ),
        )
    )
    actions = build_hosting_actions(profiles=lambda pid: PROFILES.get(pid), clock=clk)
    engine = Orchestrator(
        mini_def,
        registry,
        clock=clk,
        new_id=runtime.new_id,
        approvals=ApprovalService(
            InMemoryApprovalRepository(),
            id_factory=runtime.new_id,
        ),
        approval_policy=ApprovalPolicy(reviewers=["rev"]),
        actions=actions,
    )
    run = engine.start(task_id="task-1", project_id="proj")
    run = engine.tick(run.id)  # implement -> CI

    # Attempt 1 at T0: pipeline=None -> PENDING_CREATION -> retry_at = T0 + 30s
    run = engine.tick(run.id)
    assert run.retry_at == T0 + timedelta(seconds=30)
    assert provider.push_calls == 1

    # Attempt 2 at T0+30s: <120s -> PENDING_CREATION -> retry_at = T0 + 90s
    clk.advance(30)
    run = engine.tick(run.id)
    assert run.retry_at == T0 + timedelta(seconds=90)
    assert provider.push_calls == 1

    # Attempt 3 at T0+90s: 90s < 120s -> PENDING_CREATION -> retry_at = T0 + 210s
    clk.advance(60)
    run = engine.tick(run.id)
    assert run.retry_at == T0 + timedelta(seconds=210)
    assert provider.push_calls == 1

    # Attempt 4 at T0+210s: UNKNOWN -> CI_ESCALATED with redacted pipeline metadata
    clk.advance(120)
    provider.pipeline = PipelineRef("77", "UNKNOWN", f"https://ci/77?t={FAKE_TOKEN}")
    run = engine.tick(run.id)
    assert run.state.stage == CI_ESCALATED_STAGE
    esc = [
        o.event
        for o in run.observations
        if o.event is not None and o.event.event_type == "WORKFLOW_ESCALATED"
    ][-1]
    assert esc.metadata["pipelineId"] == "77"
    assert FAKE_TOKEN not in esc.metadata["pipelineUrl"]

    # RESUME -> PASS without re-pushing
    provider.pipeline = PipelineRef("77", "PASS", "https://ci/77")
    engine.resume(run.id, reason="Re-check", operator="op")
    run = engine.tick(run.id)
    assert run.state.stage == "COMPLETED"
    assert provider.push_calls == 1
    assert FAKE_TOKEN not in caplog.text
