from __future__ import annotations

import socket
from datetime import UTC, datetime

from asf.agents._shared.model_call import call_model
from asf.configuration.platform import RetryPolicySettings
from asf.contracts.models import AgentResult, ModelMessage, ModelRequest, PlatformError, RunMetrics
from asf.models.errors import ModelGatewayError
from asf.orchestrator.code_loop import FIX_STEP, CodeLoopPolicy
from tests.unit.test_fix_diagnostics import _approve_review, _build_orchestrator, _start_run

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class _RefusingGateway:
    def complete(self, request: ModelRequest):
        del request
        raise ConnectionRefusedError("[WinError 10061] No connection could be made")


def test_call_model_maps_connection_refused_to_retryable_integration_error() -> None:
    req = ModelRequest(messages=[ModelMessage(role="user", content="hi")], model="m1")
    try:
        call_model(_RefusingGateway(), req)
    except ModelGatewayError as err:
        assert err.code == "INTEGRATION_UNAVAILABLE"
        assert "unreachable" in err.message.lower()
    else:
        raise AssertionError("Expected ModelGatewayError")


def test_retryable_integration_unavailable_uses_fix_retry_policy_without_failing() -> None:
    orch, _ = _build_orchestrator(
        implement_fn=lambda req, _n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-implement",
            status="FAILED",
            output={},
            errors=[
                PlatformError(
                    code="INTEGRATION_UNAVAILABLE",
                    message="Model provider unreachable at 127.0.0.1:11434",
                    category="INTEGRATION",
                    details={},
                    retryable=True,
                    timestamp=NOW,
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        review_fn=_approve_review,
        test_fn=lambda req, _n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "PASS"},
            artifacts=[],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        fix_fn=lambda req, _n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-fix",
            status="FAILED",
            output={},
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
    )
    orch._code_loop = CodeLoopPolicy(
        max_fixes=3,
        fix_retry_policy=RetryPolicySettings(max_attempts=3, backoff_seconds=5),
    )
    run = _start_run(orch)
    ticked = orch.tick(run.id)
    while ticked.retry_at is None and ticked.state.stage not in ("FAILED", "COMPLETED"):
        ticked = orch.tick(run.id)
    assert ticked.id == run.id
    assert ticked.state.stage != "FAILED"
    assert ticked.retry_at is not None
    assert ticked.state.revisions.get(FIX_STEP, 0) == 0


def test_check_provider_reachable_reports_unreachable_host_and_port() -> None:
    from asf.orchestrator.sandbox_preflight import check_provider_reachable

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    ok, msg = check_provider_reachable(f"http://127.0.0.1:{port}", timeout=0.3)
    assert ok is False
    assert f"provider unreachable at 127.0.0.1:{port}" in msg
