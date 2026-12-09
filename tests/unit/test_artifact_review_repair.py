"""Tests for ArtifactReviewAgent bounded schema repair, fallback, and RunBudget."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from asf.agents.artifact_review import ArtifactReviewAgent, ArtifactReviewSettings
from asf.agents.artifact_review.prompts import ArtifactReviewPrompts
from asf.agents.base import AgentRequest, AgentRuntime

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.model_settings import ModelSettings, SettingsRoutingGateway
from asf.contracts.models import Artifact, ModelMessage, ModelRequest, ModelResponse, ModelUsage
from asf.models.errors import ModelGatewayError
from asf.orchestrator.budget import RunBudget
from tests.unit.test_ai_review_stage import START as NOW
from tests.unit.test_ai_review_stage import Harness, full_contents, gated


class _ScriptedReviewGateway:
    def __init__(self, outcomes: list[ModelResponse | Exception]) -> None:
        self._outcomes = list(outcomes)
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


_VALID_SPEC_TEXT = "\n".join(
    [
        "## Background / Goal\nBuild feature X.",
        "## Scope (in / out)\nIn: feature X. Out: everything else.",
        "## Functional requirements\n- REQ-1: The system shall do X.",
        "## Non-functional requirements\nFast and reliable.",
        "## Acceptance criteria\n- AC-1: REQ-1 passes.",
        "## Open questions\nNone.",
        "## Revision history\n- v1: initial.",
    ]
)


def _review_request() -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        task_id="task-1",
        project_id="project-1",
        workflow_id="wf-1",
        agent_id="agent-artifact-review",
        input={"stage": "spec", "round": 1},
        context={"highRisk": True},
        artifacts=[
            Artifact(
                id="art-spec-1",
                type="SPEC",
                name="spec.md",
                version="1",
                content={"format": "markdown", "text": _VALID_SPEC_TEXT},
                created_by="agent-spec",
                created_at=NOW,
            ),
        ],
    )


def _valid_reply(*, severity: str = "MAJOR") -> str:
    return json.dumps(
        {
            "findings": [
                {
                    "id": "F-001",
                    "severity": severity,
                    "category": "CLARITY",
                    "location": "## Overview",
                    "problem": "Missing boundary.",
                    "required_change": "Specify the boundary.",
                    "status": "NEW",
                }
            ],
            "summary": "One finding.",
        }
    )


def _model_response(content: str) -> ModelResponse:
    return ModelResponse(
        content=content,
        model="primary-model",
        finish_reason="stop",
        usage=ModelUsage(prompt_tokens=10, completion_tokens=5),
    )


def test_wrong_severity_enum_triggers_bounded_repair_and_succeeds() -> None:
    gateway = _ScriptedReviewGateway(
        [
            _model_response(_valid_reply(severity="HIGH")),
            _model_response(_valid_reply(severity="MAJOR")),
        ]
    )
    agent = ArtifactReviewAgent(
        AgentRuntime(models=gateway, clock=lambda: NOW, new_id=lambda: "id-1"),
        ArtifactReviewSettings(
            prompts=ArtifactReviewPrompts(system="Review"),
            max_schema_repairs=2,
        ),
    )

    result = agent.execute(_review_request())

    assert result.status == "SUCCESS"
    assert len(gateway.requests) == 2
    repair_msg = gateway.requests[1].messages[-1].content
    assert "<untrusted_previous_response>" in repair_msg
    assert "Validation error:" in repair_msg
    assert result.metrics.model_calls == 2


def test_schema_exhausted_blocks_run_without_pass_or_severity_remap() -> None:
    steps = [gated("spec", "spec", "SPEC", [])]
    harness = Harness(
        steps,
        replies=[
            _valid_reply(severity="HIGH"),
            _valid_reply(severity="HIGH"),
            _valid_reply(severity="CRITICAL"),
        ],
        contents=full_contents(),
    )
    run = harness.start()
    harness.engine.tick(run.id)  # producer -> SPEC_REVIEW
    harness.engine.tick(run.id)  # primary + 2 repairs all invalid -> BLOCKED

    run = harness.engine.get(run.id)
    assert run.state.stage == "SPEC_REVIEW"
    req = harness.engine.pending_approval(run.id)
    assert req.status == "PENDING"
    assert req.metadata["aiReviewFallback"]["code"] == "LLM_INVALID_RESPONSE"
    assert "SPEC" in run.artifacts
    assert all(d.decision != "APPROVED" for d in harness.decisions())


def test_explicit_fallback_model_used_only_when_configured() -> None:
    gateway = _ScriptedReviewGateway(
        [
            ModelGatewayError("LLM_TIMEOUT", "primary timed out"),
            _model_response(_valid_reply(severity="MINOR")),
        ]
    )
    agent = ArtifactReviewAgent(
        AgentRuntime(models=gateway, clock=lambda: NOW, new_id=lambda: "id-1"),
        ArtifactReviewSettings(
            prompts=ArtifactReviewPrompts(system="Review"),
            model="primary-model",
            fallback_models=("fallback-model",),
            max_schema_repairs=0,
        ),
    )

    result = agent.execute(_review_request())

    assert result.status == "SUCCESS"
    assert [req.model for req in gateway.requests] == ["primary-model", "fallback-model"]


def test_run_budget_exhausted_in_review_blocks_run() -> None:
    steps = [gated("spec", "spec", "SPEC", [])]
    harness = Harness(steps, replies=[_valid_reply(severity="MAJOR")], contents=full_contents())
    harness.engine._budget = RunBudget(max_model_calls=1)
    run = harness.start()
    harness.engine.tick(run.id)  # producer -> SPEC_REVIEW
    run = harness.engine.get(run.id)
    # Seed 2 model calls on spec result so RunBudget(max_model_calls=1) is exceeded before review
    with harness.engine._edit(run.id) as editable:
        last = editable.results[-1]
        editable.results[-1] = last.model_copy(
            update={"metrics": last.metrics.model_copy(update={"model_calls": 2})}
        )

    harness.engine.tick(run.id)  # budget exceeded at SPEC_REVIEW -> BLOCKED(BUDGET_EXHAUSTED)
    run = harness.engine.get(run.id)
    assert run.state.stage == "BLOCKED"
    assert run.blocked_reason == "BUDGET_EXHAUSTED"
    assert run.errors[-1].code == "RUN_BUDGET_EXCEEDED"


def test_repair_loop_respects_run_budget_call_cap() -> None:
    """Reproduce P1: max_model_calls=1 with 2 invalid + 1 valid reply stops at 1 call."""
    steps = [gated("spec", "spec", "SPEC", [])]
    harness = Harness(
        steps,
        replies=[
            _valid_reply(severity="HIGH"),
            _valid_reply(severity="HIGH"),
            _valid_reply(severity="MAJOR"),
        ],
        contents=full_contents(),
    )
    harness.engine._budget = RunBudget(max_model_calls=1)
    run = harness.start()
    harness.engine.tick(run.id)  # producer -> SPEC_REVIEW
    harness.engine.tick(run.id)  # reviewer attempt 1 invalid; repair call 2 denied

    run = harness.engine.get(run.id)
    assert run.state.stage == "BLOCKED"
    assert run.blocked_reason == "BUDGET_EXHAUSTED"
    assert run.errors[-1].code == "RUN_BUDGET_EXCEEDED"
    assert len(harness.gateway.requests) == 1
    assert sum(r.metrics.model_calls for r in run.results) == 1


def test_fallback_respects_run_budget_call_cap() -> None:
    """Budget exhaustion during fallback must not call the fallback model."""
    steps = [gated("spec", "spec", "SPEC", [])]
    harness = Harness(steps, replies=[], contents=full_contents())
    # Replace reviewer with one configured with a fallback model and failing primary
    gateway = _ScriptedReviewGateway(
        [
            ModelGatewayError("LLM_TIMEOUT", "primary timed out"),
            _model_response(_valid_reply(severity="MINOR")),
        ]
    )
    agent = ArtifactReviewAgent(
        AgentRuntime(models=gateway, clock=lambda: NOW, new_id=lambda: "id-fb"),
        ArtifactReviewSettings(
            prompts=ArtifactReviewPrompts(system="Review"),
            model="primary-model",
            fallback_models=("fallback-model",),
            max_schema_repairs=0,
        ),
    )
    harness.engine._registry._agents[agent.metadata.id] = agent
    harness.engine._registry._types[agent.metadata.type] = agent.metadata.id
    harness.engine._budget = RunBudget(max_model_calls=1)
    run = harness.start()
    harness.engine.tick(run.id)  # producer -> SPEC_REVIEW
    harness.engine.tick(run.id)  # primary fails (1 call used), fallback denied

    run = harness.engine.get(run.id)
    assert run.state.stage == "BLOCKED"
    assert run.blocked_reason == "BUDGET_EXHAUSTED"
    assert [req.model for req in gateway.requests] == ["primary-model"]


def test_settings_routing_gateway_honors_authorized_fallback_and_blocks_untrusted(
    tmp_path: Path,
) -> None:
    """SettingsRoutingGateway routes normal calls to primary and fallback to configured model."""
    settings_path = tmp_path / "model_settings.json"
    settings = ModelSettings(settings_path)
    settings.update(
        {
            "provider": "openai",
            "model": "primary-model",
            "baseUrl": "http://localhost:9999/v1",
            "apiKey": "sk-test-placeholder",
            "agentFallbacks": {"artifact-review": ["fallback-model"]},
        }
    )
    fake_adapter = _ScriptedReviewGateway(
        [
            _model_response(_valid_reply(severity="MINOR")),  # normal call (ignores request.model)
            ModelGatewayError("LLM_TIMEOUT", "primary timed out"),
            _model_response(_valid_reply(severity="MINOR")),  # fallback call
        ]
    )
    factory_calls: list[str] = []

    def _fake_factory(effective: dict[str, Any], _transport: Any) -> _ScriptedReviewGateway:
        factory_calls.append(effective["provider"])
        return fake_adapter

    routing = SettingsRoutingGateway(
        settings,
        fallback=_ScriptedReviewGateway([]),
        gateway_factory=_fake_factory,
    )

    # 1. Ordinary call with untrusted request.model override still uses primary-model
    normal_req = ModelRequest(
        messages=[ModelMessage(role="user", content="review")],
        model="untrusted-override",
        metadata={"agentId": "agent-artifact-review"},
    )
    routing.complete(normal_req)
    assert fake_adapter.requests[0].model == "primary-model"

    # 2. Invalid or unauthorized authorizedFallbackModel is rejected
    for bad_fallback in ("bad model with space", "syntactically-valid-but-unauthorized"):
        bad_req = ModelRequest(
            messages=[ModelMessage(role="user", content="review")],
            model=bad_fallback,
            metadata={
                "agentId": "agent-artifact-review",
                "authorizedFallbackModel": bad_fallback,
            },
        )
        try:
            routing.complete(bad_req)
            raise AssertionError(f"Expected LLM_BAD_REQUEST for {bad_fallback}")
        except ModelGatewayError as exc:
            assert exc.code == "LLM_BAD_REQUEST"

    # 3. ArtifactReviewAgent fallback reaches adapter with fallback-model on same provider
    agent = ArtifactReviewAgent(
        AgentRuntime(models=routing, clock=lambda: NOW, new_id=lambda: "id-route"),
        ArtifactReviewSettings(
            prompts=ArtifactReviewPrompts(system="Review"),
            model="primary-model",
            fallback_models=("fallback-model",),
            max_schema_repairs=0,
        ),
    )
    result = agent.execute(_review_request())
    assert result.status == "SUCCESS"
    assert [req.model for req in fake_adapter.requests[1:]] == ["primary-model", "fallback-model"]
    assert "authorizedFallbackModel" not in fake_adapter.requests[2].metadata
    assert factory_calls == ["openai"]


def test_token_admission_denies_99_of_100_prompt_and_caps_completion_tokens() -> None:
    """99/100 prompt tokens used denies next call; 99/100 completion tokens caps max_tokens=1."""
    from asf.models.counting import (
        CallBudgetGuard,
        CountingGateway,
        RunBudgetExceededError,
        track_model_calls,
    )

    inner = _ScriptedReviewGateway([_model_response("ok")])
    gateway = CountingGateway(inner)

    # Prompt tokens 99/100 + outgoing message (>1 token) -> denied before calling inner
    guard_prompt = CallBudgetGuard(used_prompt_tokens=99, max_prompt_tokens=100)
    with track_model_calls(timeout_seconds=None, clock=lambda: NOW, budget=guard_prompt):
        try:
            gateway.complete(
                ModelRequest(messages=[ModelMessage(role="user", content="hello world")])
            )
            raise AssertionError("Expected RUN_BUDGET_EXCEEDED")
        except RunBudgetExceededError as exc:
            assert exc.code == "RUN_BUDGET_EXCEEDED"
    assert len(inner.requests) == 0

    # Completion tokens 99/100 -> admitted with max_tokens capped to 1
    guard_comp = CallBudgetGuard(used_completion_tokens=99, max_completion_tokens=100)
    with track_model_calls(timeout_seconds=None, clock=lambda: NOW, budget=guard_comp):
        gateway.complete(
            ModelRequest(
                messages=[ModelMessage(role="user", content="hi")],
                parameters={"max_tokens": 500},
            )
        )
    assert inner.requests[0].parameters["max_tokens"] == 1


def test_atomic_concurrent_budget_reservation_admits_only_one_call() -> None:
    """Two concurrent threads under max_calls=1 admit only 1 call; the 2nd fails closed."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from asf.models.counting import (
        CallBudgetGuard,
        CountingGateway,
        RunBudgetExceededError,
        track_model_calls,
    )

    entered = threading.Event()
    release = threading.Event()

    class _BlockingGateway:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, request: ModelRequest) -> ModelResponse:
            self.calls += 1
            entered.set()
            release.wait(timeout=2.0)
            return _model_response("ok")

    inner = _BlockingGateway()
    gateway = CountingGateway(inner)
    guard = CallBudgetGuard(max_calls=1)

    def _worker(tracker_ctx: Any) -> str:
        from asf.models.counting import _current

        tok = _current.set(tracker_ctx)
        try:
            gateway.complete(ModelRequest(messages=[ModelMessage(role="user", content="hi")]))
            return "OK"
        except (ModelGatewayError, RunBudgetExceededError) as exc:
            return exc.code
        finally:
            _current.reset(tok)

    with (
        track_model_calls(timeout_seconds=None, clock=lambda: NOW, budget=guard) as tracker,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        f1 = pool.submit(_worker, tracker)
        assert entered.wait(timeout=2.0)
        f2 = pool.submit(_worker, tracker)
        code2 = f2.result(timeout=2.0)
        release.set()
        code1 = f1.result(timeout=2.0)

    assert sorted([code1, code2]) == ["OK", "RUN_BUDGET_EXCEEDED"]
    assert inner.calls == 1


def test_unknown_usage_failure_retains_conservative_prompt_estimate() -> None:
    """A failed call with unknown usage must not replenish the prompt token allowance."""
    from asf.models.counting import CallBudgetGuard, CountingGateway, track_model_calls

    inner = _ScriptedReviewGateway([ModelGatewayError("LLM_TIMEOUT", "timeout without usage")])
    gateway = CountingGateway(inner)
    guard = CallBudgetGuard(max_prompt_tokens=20)
    with track_model_calls(timeout_seconds=None, clock=lambda: NOW, budget=guard) as tracker:
        try:
            gateway.complete(
                ModelRequest(messages=[ModelMessage(role="user", content="hello world!")])
            )
            raise AssertionError("Expected LLM_TIMEOUT")
        except ModelGatewayError as exc:
            assert exc.code == "LLM_TIMEOUT"
        assert tracker.unknown_usage_calls == 1
        assert tracker.prompt_tokens > 0


def test_factory_wires_repair_and_fallback_and_respects_allowlist(tmp_path: Path) -> None:
    """build_artifact_review_agent wires max_schema_repairs and fallback_models into runtime."""
    from pathlib import Path as _Path

    from asf.agents.artifact_review.factory import build_artifact_review_agent
    from asf.configuration.platform import AgentSettings, ModelProfile, ModelsConfig, PlatformConfig

    platform = PlatformConfig(
        models=ModelsConfig(profiles={"rev": ModelProfile(provider="openai", model="primary-m")}),
        agents={
            "artifact-review": AgentSettings(
                model_profile="rev",
                max_schema_repairs=1,
                fallback_models=["fb-allowed"],
            )
        },
    )
    settings = ModelSettings(tmp_path / "ms.json")
    settings.update(
        {
            "provider": "openai",
            "model": "primary-m",
            "baseUrl": "http://localhost:9999/v1",
            "apiKey": "sk-test-placeholder",
            "agentFallbacks": {"artifact-review": ["fb-allowed"]},
        }
    )
    fake_adapter = _ScriptedReviewGateway(
        [
            _model_response(_valid_reply(severity="HIGH")),
            _model_response(_valid_reply(severity="HIGH")),  # 1 repair exhausted -> fallback
            _model_response(_valid_reply(severity="MINOR")),
        ]
    )
    routing = SettingsRoutingGateway(
        settings, fallback=_ScriptedReviewGateway([]), gateway_factory=lambda _e, _t: fake_adapter
    )
    agent = build_artifact_review_agent(
        AgentRuntime(models=routing, clock=lambda: NOW, new_id=lambda: "id-fac"),
        platform,
        _Path("templates"),
    )
    result = agent.execute(_review_request())
    assert result.status == "SUCCESS"
    assert [req.model for req in fake_adapter.requests] == ["primary-m", "primary-m", "fb-allowed"]


def test_unknown_and_partial_usage_retain_completion_allowance() -> None:
    """Unknown or partial usage must retain reserved completion allowance across calls."""
    from asf.models.counting import (
        CallBudgetGuard,
        CountingGateway,
        RunBudgetExceededError,
        track_model_calls,
    )

    # 1. Unknown usage (LLM_TIMEOUT without usage) retains max_completion_tokens=10
    inner = _ScriptedReviewGateway([ModelGatewayError("LLM_TIMEOUT", "no usage")])
    gateway = CountingGateway(inner)
    guard = CallBudgetGuard(max_completion_tokens=10)
    with track_model_calls(timeout_seconds=None, clock=lambda: NOW, budget=guard) as tracker:
        try:
            gateway.complete(ModelRequest(messages=[ModelMessage(role="user", content="hi")]))
            raise AssertionError("Expected LLM_TIMEOUT")
        except ModelGatewayError as exc:
            assert exc.code == "LLM_TIMEOUT"
        assert tracker.completion_tokens == 10
        assert tracker.unknown_usage_calls == 1
        try:
            gateway.complete(ModelRequest(messages=[ModelMessage(role="user", content="hi")]))
            raise AssertionError("Expected RUN_BUDGET_EXCEEDED")
        except RunBudgetExceededError as exc:
            assert exc.code == "RUN_BUDGET_EXCEEDED"
    assert len(inner.requests) == 1
    assert inner.requests[0].parameters["max_tokens"] == 10

    # 2. Partial usage (prompt_tokens=3, no completion_tokens) still retains completion_reserve=10
    partial_err = ModelGatewayError(
        "LLM_TIMEOUT", "partial", details={"usage": {"prompt_tokens": 3}}
    )
    inner2 = _ScriptedReviewGateway([partial_err])
    gateway2 = CountingGateway(inner2)
    with track_model_calls(timeout_seconds=None, clock=lambda: NOW, budget=guard) as tracker2:
        try:
            gateway2.complete(ModelRequest(messages=[ModelMessage(role="user", content="hi")]))
            raise AssertionError("Expected LLM_TIMEOUT")
        except ModelGatewayError:
            pass
        assert tracker2.prompt_tokens == 3
        assert tracker2.completion_tokens == 10
        assert tracker2.unknown_usage_calls == 1
        try:
            gateway2.complete(ModelRequest(messages=[ModelMessage(role="user", content="hi")]))
            raise AssertionError("Expected RUN_BUDGET_EXCEEDED")
        except RunBudgetExceededError as exc:
            assert exc.code == "RUN_BUDGET_EXCEEDED"


def test_direct_and_factory_default_max_schema_repairs() -> None:
    """Direct and factory construction both default to 2 repairs; explicit 0 disables repair."""
    from asf.agents.artifact_review.factory import build_artifact_review_agent
    from asf.configuration.platform import PlatformConfig

    direct_settings = ArtifactReviewSettings(prompts=ArtifactReviewPrompts(system="Review"))
    assert direct_settings.max_schema_repairs == 2

    gw_direct = _ScriptedReviewGateway(
        [
            _model_response(_valid_reply(severity="HIGH")),
            _model_response(_valid_reply(severity="HIGH")),
            _model_response(_valid_reply(severity="MINOR")),
        ]
    )
    direct_agent = ArtifactReviewAgent(
        AgentRuntime(models=gw_direct, clock=lambda: NOW, new_id=lambda: "id-dir"),
        direct_settings,
    )
    assert direct_agent.execute(_review_request()).status == "SUCCESS"
    assert len(gw_direct.requests) == 3

    gw_factory = _ScriptedReviewGateway([])
    factory_agent = build_artifact_review_agent(
        AgentRuntime(models=gw_factory, clock=lambda: NOW, new_id=lambda: "id-fd"),
        PlatformConfig(),
        Path("templates"),
    )
    assert factory_agent._settings.max_schema_repairs == 2

    gw_disabled = _ScriptedReviewGateway(
        [
            _model_response(_valid_reply(severity="HIGH")),
            _model_response(_valid_reply(severity="MINOR")),
        ]
    )
    disabled_agent = ArtifactReviewAgent(
        AgentRuntime(models=gw_disabled, clock=lambda: NOW, new_id=lambda: "id-dis"),
        ArtifactReviewSettings(
            prompts=ArtifactReviewPrompts(system="Review"), max_schema_repairs=0
        ),
    )
    disabled_res = disabled_agent.execute(_review_request())
    assert disabled_res.status == "FAILED"
    assert disabled_res.errors[0].code == "LLM_INVALID_RESPONSE"
    assert disabled_res.errors[0].details["errorClass"] == "REVIEWER_SCHEMA_EXHAUSTED"
    assert len(gw_disabled.requests) == 1
