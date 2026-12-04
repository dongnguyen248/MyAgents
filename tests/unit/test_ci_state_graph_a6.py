"""Tests for A6: CI state machine graph reachability and no orphan edges."""

from __future__ import annotations

from collections import deque

from asf.orchestrator.ci_escalation import ci_escalation_graph
from asf.orchestrator.code_loop import CodeLoopPolicy, loop_graph
from asf.state_machine import StageKind, build_graph
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.unit.test_ci_feedback_c3 import _code_loop_definition

_TERMINAL_KINDS = frozenset(
    {
        StageKind.COMPLETED,
        StageKind.COMPLETED_WITH_WARNINGS,
        StageKind.FAILED,
        StageKind.CANCELLED,
        StageKind.BLOCKED,
    }
)


def _ci_pipeline_definition() -> WorkflowDefinition:
    base = _code_loop_definition()
    ci_step = WorkflowStepDef(
        id="ci-gate",
        name="CI Gate",
        type="ACTION",
        stage="CI_GATING",
        action="run-pipeline",
        requires_approval=False,
        consumes=["CODE"],
        produces=["CI_REPORT"],
    )
    return WorkflowDefinition(
        id=base.id,
        name=base.name,
        version=base.version,
        steps=[*base.steps, ci_step],
    )


def test_ci_state_graph_has_no_orphan_edges_and_all_stages_reachable() -> None:
    defn = _ci_pipeline_definition()
    graph = ci_escalation_graph(
        loop_graph(build_graph(defn), defn, CodeLoopPolicy(max_fixes=2)),
        defn,
    )
    stage_names = {s.name for s in graph.stages}
    for edge in graph.edges:
        assert edge.source in stage_names, f"Orphan source: {edge.source}"
        assert edge.target in stage_names, f"Orphan target: {edge.target}"

    adj: dict[str, list[str]] = {s.name: [] for s in graph.stages}
    for edge in graph.edges:
        adj[edge.source].append(edge.target)

    # Every stage reachable from NEW
    seen = {"NEW"}
    q = deque(["NEW"])
    while q:
        cur = q.popleft()
        for nxt in adj[cur]:
            if nxt not in seen:
                seen.add(nxt)
                q.append(nxt)
    assert seen == stage_names

    # Every non-terminal stage has at least one outgoing edge
    for stage in graph.stages:
        if stage.kind not in _TERMINAL_KINDS:
            assert adj[stage.name], f"Non-terminal stage {stage.name} has no outgoing edge"


def test_code_loop_ci_escalation_has_no_orphan_edges() -> None:
    defn = _code_loop_definition()
    graph = ci_escalation_graph(
        loop_graph(build_graph(defn), defn, CodeLoopPolicy(max_fixes=2)),
        defn,
    )
    stage_names = {s.name for s in graph.stages}
    adj: dict[str, list[str]] = {s.name: [] for s in graph.stages}
    for edge in graph.edges:
        assert edge.source in stage_names
        assert edge.target in stage_names
        adj[edge.source].append(edge.target)
    for stage in graph.stages:
        if stage.kind not in _TERMINAL_KINDS:
            assert adj[stage.name], f"Non-terminal stage {stage.name} has no outgoing edge"
