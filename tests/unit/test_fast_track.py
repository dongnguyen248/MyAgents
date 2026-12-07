from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from asf.common.constants.workflow import WORKFLOW_PROFILE_QUICK, WORKFLOW_PROFILE_QUICK_REVIEW
from asf.orchestrator.code_loop import FIX_STAGE, CodeLoopPolicy, code_steps, loop_graph
from asf.orchestrator.fast_track import (
    SyntheticSeedInput,
    is_quick_profile,
    seed_synthetic_artifacts,
)
from asf.state_machine.graph import build_graph
from asf.state_machine.triggers import Trigger
from asf.workflow.loader import load_workflow

_WF_DIR = Path(__file__).resolve().parents[2] / "workflow-definitions"


def test_is_quick_profile() -> None:
    assert is_quick_profile({"workflowProfile": WORKFLOW_PROFILE_QUICK}) is True
    assert is_quick_profile({"workflowProfile": WORKFLOW_PROFILE_QUICK_REVIEW}) is True
    assert is_quick_profile({"workflowProfile": "full"}) is False
    assert is_quick_profile({}) is False


def test_seed_synthetic_artifacts_produces_valid_spec_plan_task() -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    artifacts = seed_synthetic_artifacts(
        SyntheticSeedInput(
            task_id="fix-typo",
            title="Fix typo in greeting",
            requirement="Change Helo to Hello in src/greet.py",
            now=now,
            new_id=iter(["art-spec", "art-plan", "art-task"]).__next__,
        )
    )
    assert set(artifacts.keys()) == {"SPEC", "PLAN", "TASK"}
    assert artifacts["SPEC"].id == "art-spec"
    assert "Change Helo to Hello" in artifacts["SPEC"].content["text"]
    tasks = artifacts["TASK"].content["tasks"]
    assert len(tasks) == 1
    assert tasks[0]["id"] == "T1"
    assert tasks[0]["expectedFiles"] == []


def test_code_loop_supports_quick_fix_without_review() -> None:
    wf = load_workflow(_WF_DIR / "quick-fix.yaml")
    steps = code_steps(wf)
    assert set(steps.keys()) == {"implement", "test"}
    graph = loop_graph(build_graph(wf), wf, CodeLoopPolicy(max_fixes=2))
    fix_complete = [
        edge.target
        for edge in graph.edges
        if edge.source == FIX_STAGE and edge.trigger == Trigger.COMPLETE
    ]
    assert fix_complete == ["TESTING"]


def test_code_loop_supports_quick_review_test_before_review() -> None:
    wf = load_workflow(_WF_DIR / "quick-review.yaml")
    steps = code_steps(wf)
    assert set(steps.keys()) == {"implement", "test", "review"}
    graph = loop_graph(build_graph(wf), wf, CodeLoopPolicy(max_fixes=2))
    fix_complete = [
        edge.target
        for edge in graph.edges
        if edge.source == FIX_STAGE and edge.trigger == Trigger.COMPLETE
    ]
    assert fix_complete == ["TESTING"]
