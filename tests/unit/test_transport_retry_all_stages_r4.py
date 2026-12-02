"""R4 tests: unified transport retry -> RETRY_WAIT -> ESCALATED across all stages."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from asf.configuration.platform import RetryPolicySettings
from asf.contracts.models import AgentResult, PlatformError, RunMetrics
from asf.orchestrator.code_loop import FIX_STEP, CodeLoopPolicy
from tests.unit.test_fix_diagnostics import (
    _approve_review,
    _build_orchestrator,
    _code_artifact,
    _start_run,
)


def _implement_ok(req, n: int) -> AgentResult:
    return AgentResult(
        request_id=req.request_id,
        agent_id="agent-implement",
        status="SUCCESS",
        output={},
        artifacts=[
            _code_artifact(
                req,
                artifact_id=f"code-{n}",
                version="1",
                changes=[{"operation": "CREATE", "path": "a.py", "content": "x = 1\n"}],
            )
        ],
        metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
    )


def _fail_fix(req, _n: int) -> AgentResult:
    return AgentResult(
        request_id=req.request_id,
        agent_id="agent-fix",
        status="FAILED",
        output={},
        metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
    )


def _pass_test(req, _n: int) -> AgentResult:
    return AgentResult(
        request_id=req.request_id,
        agent_id="agent-test",
        status="SUCCESS",
        output={"verdict": "PASS"},
        artifacts=[],
        metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
    )


def _unavailable_result(request_id: str, agent_id: str, now: datetime) -> AgentResult:
    return AgentResult(
        request_id=request_id,
        agent_id=agent_id,
        status="FAILED",
        output={},
        errors=[
            PlatformError(
                code="INTEGRATION_UNAVAILABLE",
                message="Model provider unreachable at 127.0.0.1:11434",
                category="INTEGRATION",
                details={},
                retryable=True,
                timestamp=now,
            )
        ],
        metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
    )


def test_spec_stage_retries_then_escalates_never_failed() -> None:
    now = [datetime(2026, 12, 1, 12, 0, tzinfo=UTC)]
    orch, _ = _build_orchestrator(
        implement_fn=_implement_ok,
        review_fn=_approve_review,
        test_fn=_pass_test,
        fix_fn=_fail_fix,
    )
    orch._clock = lambda: now[0]
    spec_agent = orch._registry.for_type("spec")
    spec_agent._handler = lambda req, _n: _unavailable_result(  # type: ignore[attr-defined]
        req.request_id, spec_agent.get_metadata().id, now[0]
    )
    orch._code_loop = CodeLoopPolicy(
        max_fixes=3,
        fix_retry_policy=RetryPolicySettings(max_attempts=3, backoff_seconds=5),
    )
    run = _start_run(orch)
    r1 = orch.tick(run.id)
    assert r1.retry_at is not None
    assert r1.state.stage == "SPEC_READY"
    assert r1.retry_attempts == 1

    now[0] = r1.retry_at + timedelta(seconds=1)
    r2 = orch.tick(run.id)
    assert r2.retry_at is not None
    assert r2.retry_attempts == 2

    now[0] = r2.retry_at + timedelta(seconds=1)
    r3 = orch.tick(run.id)
    assert r3.state.stage == "SPEC_READY_ESCALATED"
    assert r3.state.stage != "FAILED"
    assert r3.state.revisions.get(FIX_STEP, 0) == 0


def test_review_stage_retries_then_escalates_without_burning_fix_budget() -> None:
    now = [datetime(2026, 12, 1, 12, 0, tzinfo=UTC)]
    orch, _ = _build_orchestrator(
        implement_fn=_implement_ok,
        review_fn=lambda req, _n: _unavailable_result(req.request_id, "agent-review", now[0]),
        test_fn=_pass_test,
        fix_fn=_fail_fix,
    )
    orch._clock = lambda: now[0]
    orch._code_loop = CodeLoopPolicy(
        max_fixes=3,
        fix_retry_policy=RetryPolicySettings(max_attempts=2, backoff_seconds=5),
    )
    run = _start_run(orch)
    for _ in range(10):
        ticked = orch.tick(run.id)
        if ticked.retry_at is not None:
            break
    assert ticked.retry_at is not None
    assert ticked.state.stage == "REVIEW"

    now[0] = ticked.retry_at + timedelta(seconds=1)
    final = orch.tick(run.id)
    assert final.state.stage == "REVIEW_ESCALATED"
    assert final.state.revisions.get(FIX_STEP, 0) == 0


def test_test_stage_retries_then_escalates_without_burning_fix_budget() -> None:
    now = [datetime(2026, 12, 1, 12, 0, tzinfo=UTC)]
    orch, _ = _build_orchestrator(
        implement_fn=_implement_ok,
        review_fn=_approve_review,
        test_fn=lambda req, _n: _unavailable_result(req.request_id, "agent-test", now[0]),
        fix_fn=_fail_fix,
    )
    orch._clock = lambda: now[0]
    orch._code_loop = CodeLoopPolicy(
        max_fixes=3,
        fix_retry_policy=RetryPolicySettings(max_attempts=2, backoff_seconds=5),
    )
    run = _start_run(orch)
    for _ in range(12):
        ticked = orch.tick(run.id)
        if ticked.retry_at is not None:
            break
    assert ticked.retry_at is not None
    assert ticked.state.stage == "TEST"

    now[0] = ticked.retry_at + timedelta(seconds=1)
    final = orch.tick(run.id)
    assert final.state.stage == "TEST_ESCALATED"
    assert final.state.revisions.get(FIX_STEP, 0) == 0
