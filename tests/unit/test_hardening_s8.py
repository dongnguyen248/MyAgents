"""S8 hardening tests: all-stage escalation, graph edges, jitter RNG, hostPort sanitization."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from asf.approval.models import ApprovalPolicy
from asf.configuration.platform import RetryPolicySettings
from asf.contracts.models import (
    AgentResult,
    PlatformError,
    RunMetrics,
)
from asf.orchestrator.ci_escalation import apply_non_success, compute_retry_delay_seconds
from asf.orchestrator.code_loop import FIX_STEP, CodeLoopPolicy
from asf.orchestrator.engine import Orchestrator
from asf.orchestrator.preflight_port import _check_provider
from asf.orchestrator.registry import AgentRegistry
from asf.state_machine import StageKind, Trigger, apply, build_graph
from asf.storage.memory import InMemoryStore
from asf.workflow.definition import WorkflowStepDef
from asf.workflow.loader import load_workflow

_ROOT = Path(__file__).resolve().parents[2]
_DEFN_PATH = _ROOT / "workflow-definitions" / "software-development.yaml"

_ALL_MODEL_STAGES = [
    ("spec", "SPEC_DRAFT", "SPEC_ESCALATED"),
    ("plan", "PLAN_DRAFT", "PLAN_ESCALATED"),
    ("task", "TASK_DRAFT", "TASK_ESCALATED"),
    ("implement", "IMPLEMENTING", "IMPLEMENTING_ESCALATED"),
    ("review", "CODE_REVIEW", "CODE_REVIEW_ESCALATED"),
    ("fix", "CODE_FIX", "CODE_FIX_ESCALATED"),
    ("test", "TESTING", "TEST_ESCALATED"),
]


def _make_engine() -> Orchestrator:
    defn = load_workflow(_DEFN_PATH)
    return Orchestrator(
        defn,
        AgentRegistry(),
        clock=lambda: datetime.now(UTC),
        new_id=lambda: str(uuid4()),
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
        code_loop=CodeLoopPolicy(),
    )


def test_graph_all_edges_valid_and_escalated_stages_resumable() -> None:
    defn = load_workflow(_DEFN_PATH)
    graph = build_graph(defn)
    stage_names = {s.name for s in graph.stages}
    assert len(graph.edges) > 0
    for edge in graph.edges:
        assert edge.source in stage_names
        assert edge.target in stage_names
    escalated = [s.name for s in graph.stages if s.kind == StageKind.ESCALATED]
    assert "SPEC_ESCALATED" in escalated
    for esc in escalated:
        resume_edges = [e for e in graph.edges if e.source == esc and e.trigger == Trigger.RESUME]
        assert len(resume_edges) == 1
        assert resume_edges[0].target in stage_names


@pytest.mark.parametrize(("step_id", "active_stage", "escalated_stage"), _ALL_MODEL_STAGES)
def test_all_model_stages_transport_escalate_without_failed_or_fix_burn_and_resume(
    step_id: str,
    active_stage: str,
    escalated_stage: str,
) -> None:
    engine = _make_engine()
    run = engine.start(task_id="T1", project_id="p1", inputs={"spec": {"requirement": "x"}})
    steps_by_id = {s.id: s for s in engine._definition.steps}
    step = steps_by_id.get(step_id) or WorkflowStepDef(
        id=step_id,
        name=step_id,
        type="fix",
        agentType="fix",
        stage=active_stage,
        requiresApproval=False,
    )
    err = AgentResult(
        requestId=str(uuid4()),
        agentId=step_id,
        status="FAILED",
        errors=[
            PlatformError(
                code="INTEGRATION_UNAVAILABLE",
                category="INTEGRATION",
                message="connection refused",
                retryable=True,
                timestamp=datetime.now(UTC),
            )
        ],
        metrics=RunMetrics(durationSeconds=0.1, revisionCount=0, attempt=1),
    )
    with engine._edit(run.id) as edited:
        edited.state = replace(edited.state, stage=active_stage)
        for _ in range(4):
            if edited.state.stage == escalated_stage:
                break
            apply_non_success(engine, edited, step, err)
    after_esc = engine.get(run.id)
    assert after_esc.state.stage == escalated_stage
    assert after_esc.state.stage != "FAILED"
    assert after_esc.state.revisions.get(FIX_STEP, 0) == 0

    with engine._edit(run.id) as edited:
        edited.state = apply(engine._graph, edited.state, Trigger.RESUME)
    assert engine.get(run.id).state.stage == active_stage


def test_compute_retry_delay_seconds_injected_rng_bounds() -> None:
    policy = RetryPolicySettings(max_attempts=3, backoff_seconds=10)
    transport_err = [SimpleNamespace(code="INTEGRATION_UNAVAILABLE")]
    other_err = [SimpleNamespace(code="LLM_INVALID_RESPONSE")]

    low = compute_retry_delay_seconds(policy, 1, transport_err, rand_fn=lambda _: 0)
    high = compute_retry_delay_seconds(policy, 1, transport_err, rand_fn=lambda n: n - 1)
    assert low == 10.0
    assert 10.0 < high <= 12.5

    capped = compute_retry_delay_seconds(
        RetryPolicySettings(max_attempts=3, backoff_seconds=2000),
        3,
        transport_err,
        rand_fn=lambda n: n - 1,
    )
    assert capped == 3600.0
    assert compute_retry_delay_seconds(policy, 1, other_err, rand_fn=lambda n: n - 1) == 10.0


def test_check_provider_strips_credentials_and_query_from_host_port() -> None:
    res = _check_provider("https://user:supersecret@127.0.0.1:9/v1?api_key=leak", timeout=0.2)
    assert res.ok is False
    assert res.host_port == "127.0.0.1:9"
    assert "supersecret" not in res.message
    assert "leak" not in res.message
