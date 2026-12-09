"""Tests for StageKind.BLOCKED, Trigger.BLOCK, blocked_reason, and old-run compatibility."""

from __future__ import annotations

import json
from datetime import timedelta

from asf.common.constants.errors import BlockedReason
from asf.orchestrator.blocked import BlockDetails, block_run_by_id
from asf.orchestrator.ci_push_state import stamp_finished_at
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import StageKind, Trigger, apply, build_graph, run_status, task_status
from tests.unit.test_ai_review_stage import Harness, full_contents, gated
from tests.unit.test_orchestrator_concurrency import start, stored_engine


def test_blocked_stage_in_graph_and_status_mapping() -> None:
    engine, _, _, _ = stored_engine(two_steps=True)
    graph = build_graph(engine._definition)
    blocked = [s for s in graph.stages if s.kind == StageKind.BLOCKED]
    assert len(blocked) == 1
    assert blocked[0].name == "BLOCKED"

    run = start(engine)
    next_state = apply(graph, run.state, Trigger.BLOCK)
    assert next_state.stage == "BLOCKED"
    assert run_status(graph, "BLOCKED") == "BLOCKED"
    assert task_status(graph, "BLOCKED") == "BLOCKED"


def test_block_run_sets_reason_error_event_and_finished_at() -> None:
    engine, _, _, _ = stored_engine(two_steps=True)
    run = start(engine)

    blocked = block_run_by_id(
        engine,
        run.id,
        BlockDetails(
            reason=BlockedReason.REVIEWER_SCHEMA_EXHAUSTED,
            code="LLM_INVALID_RESPONSE",
            message="Reviewer schema repair exhausted",
            category="AGENT",
        ),
    )

    assert blocked.state.stage == "BLOCKED"
    assert blocked.blocked_reason == "REVIEWER_SCHEMA_EXHAUSTED"
    assert blocked.finished_at is not None
    assert blocked.errors[-1].code == "LLM_INVALID_RESPONSE"
    assert any(
        obs.event is not None and obs.event.event_type == "WORKFLOW_BLOCKED"
        for obs in blocked.observations
    )


def test_old_run_snapshot_loads_without_definition_or_settings_mismatch() -> None:
    engine, _, _, store = stored_engine(two_steps=True)
    run = start(engine)
    raw = json.loads(run.model_dump_json())
    raw.pop("blocked_reason", None)
    old_run = WorkflowExecution.model_validate(raw)
    store._runs[old_run.id] = old_run

    loaded = engine._load(old_run.id)
    assert loaded.id == old_run.id
    assert loaded.blocked_reason is None
    assert loaded.state.stage == old_run.state.stage


def test_tick_blocked_stamps_finished_at_survives_reload_and_is_stable() -> None:
    from asf.models.errors import ModelGatewayError
    from tests.unit.test_ai_review_stage import _drive_reviewer_failure, _RaisingModels

    steps = [gated("spec", "spec", "SPEC", [])]
    harness = Harness(
        steps,
        replies=[],
        contents=full_contents(),
        gateway_wrapper=lambda _inner: _RaisingModels(
            ModelGatewayError("LLM_MODEL_NOT_SUPPORTED", "bad model")
        ),
    )
    blocked = _drive_reviewer_failure(harness)
    assert blocked.state.stage == "BLOCKED"
    assert blocked.blocked_reason == "PROVIDER_UNAVAILABLE"
    first_finished = blocked.finished_at
    assert first_finished is not None

    # Reload via JSON round-trip
    reloaded = WorkflowExecution.model_validate_json(blocked.model_dump_json())
    assert reloaded.finished_at == first_finished

    # Repeated stamp / clock advance must not mutate existing finished_at
    later = first_finished + timedelta(seconds=30)
    stamp_finished_at(harness.engine._graph, reloaded, later)
    assert reloaded.finished_at == first_finished
