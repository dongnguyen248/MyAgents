from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.service.review_state import escalation_waiting
from asf.contracts.models import Artifact
from asf.orchestrator.code_loop import FIX_STEP, CodeLoopPolicy
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_budget import handle_fix_budget_exhausted
from asf.orchestrator.fix_diagnostics import escalate_no_progress
from asf.orchestrator.handoff_report import fix_progress_of, generate_handoff_report
from asf.state_machine.graph import Edge, StageGraph, StageInfo
from asf.state_machine.machine import RunState
from asf.state_machine.triggers import StageKind, Trigger


def _make_run(
    *,
    stage: str = "TEST_ESCALATED",
    revisions: dict[str, int] | None = None,
    context: dict | None = None,
) -> WorkflowExecution:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    return WorkflowExecution(
        id="run-handoff-1",
        task_id="task-1",
        project_id="myagent",
        state=RunState(stage=stage, revisions=revisions or {FIX_STEP: 2}),
        context=context if context is not None else {},
        artifacts={
            "CODE": Artifact(
                id="code-1",
                type="CODE",
                name="CODE",
                version="v1",
                created_by="agent-implement",
                content={"filesTouched": ["src/utils.py", "tests/test_utils.py"]},
                created_at=now,
            )
        },
        started_at=now,
        updated_at=now,
    )


def test_generate_handoff_report_stalled_and_redacts_secrets() -> None:
    secret_sig = "AssertionError token=ghp_" + ("a" * 36)
    run = _make_run(
        context={
            "_fixAttempts": [
                {
                    "attempt": 1,
                    "timestamp": "2026-12-10T12:00:00Z",
                    "model": "gpt-5",
                    "outcome": "STALLED",
                    "failed_count_before": 2,
                    "failed_count_after": 2,
                    "delta": 0,
                    "failed_tests": ["tests/test_utils.py::test_add"],
                    "error_signature": secret_sig,
                },
                {
                    "attempt": 2,
                    "timestamp": "2026-12-10T12:01:00Z",
                    "model": "gpt-5",
                    "outcome": "STALLED",
                    "failed_count_before": 2,
                    "failed_count_after": 2,
                    "delta": 0,
                    "failed_tests": ["tests/test_utils.py::test_add"],
                    "error_signature": secret_sig,
                },
            ]
        }
    )
    report = generate_handoff_report(run, "Fix stalled: repeated failure")
    assert report["confidence"] == "high"
    assert "2 attempts" in report["rootCauseHypothesis"]
    assert "ghp_" not in report["rootCauseHypothesis"]
    assert "ghp_" not in report["markdown"]
    assert report["topFiles"] == ["tests/test_utils.py", "src/utils.py"]
    assert len(report["attemptsTimeline"]) == 2
    assert "Escalation Handoff Report" in report["markdown"]


def test_generate_handoff_report_triage_classes() -> None:
    spec_run = _make_run(
        context={
            "_lastTriageClass": "SPEC_OR_PLAN_ISSUE",
            "_lastTriageReason": "Spec conflicts with existing endpoint",
        }
    )
    spec_report = generate_handoff_report(spec_run, "Spec mismatch")
    assert spec_report["confidence"] == "high"
    assert "Specification or plan mismatch" in spec_report["rootCauseHypothesis"]
    assert any("Rewind" in s for s in spec_report["suggestedNextSteps"])

    flaky_run = _make_run(context={"_lastTriageClass": "TEST_ISSUE"})
    flaky_report = generate_handoff_report(flaky_run, "Flaky test")
    assert flaky_report["confidence"] == "high"
    assert "Flaky" in flaky_report["rootCauseHypothesis"]


def test_escalation_waiting_legacy_vs_populated_report() -> None:
    legacy_run = _make_run(context={})
    legacy_waiting = escalation_waiting(
        legacy_run,
        None,
        {"kind": "NONE", "suggestedActions": []},
        {"used": 2, "max": 3},
    )
    assert "handoffReport" not in legacy_waiting
    assert "fixAttempts" not in legacy_waiting
    assert legacy_waiting["fixProgress"]["used"] == 2
    assert legacy_waiting["fixProgress"]["baseBudget"] == 3

    populated_run = _make_run(
        context={
            "_fixAttempts": [{"attempt": 1, "outcome": "PROGRESS"}],
            "_handoffReport": {"statusSummary": "ok", "markdown": "# report"},
        }
    )
    populated_waiting = escalation_waiting(
        populated_run,
        None,
        {"kind": "NONE", "suggestedActions": []},
        {"used": 2, "max": 3},
    )
    assert populated_waiting["handoffReport"] == {"statusSummary": "ok", "markdown": "# report"}
    assert populated_waiting["fixAttempts"] == [{"attempt": 1, "outcome": "PROGRESS"}]
    assert populated_waiting["fixProgress"]["lastOutcome"] == "PROGRESS"


def test_fix_progress_of_extended_budget() -> None:
    run = _make_run(
        revisions={FIX_STEP: 4},
        context={
            "_extraFixBudget": 2,
            "_fixAttempts": [{"attempt": 4, "outcome": "PROGRESS"}],
            "_flakyRerunsUsed": 1,
        },
    )
    progress = fix_progress_of(run, CodeLoopPolicy(max_fixes=3, hard_cap_fixes=6))
    assert progress["used"] == 4
    assert progress["baseBudget"] == 3
    assert progress["extraBudget"] == 2
    assert progress["hardCap"] == 8
    assert progress["effectiveMax"] == 8
    assert progress["flakyRerunsUsed"] == 1


def test_orchestrator_escalation_helpers_record_handoff_report() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    events: list[tuple[str, str]] = []
    graph = StageGraph(
        stages=(
            StageInfo("TESTING", StageKind.DRAFT),
            StageInfo("TEST_ESCALATED", StageKind.ESCALATED),
        ),
        edges=(Edge("TESTING", Trigger.ESCALATE, "TEST_ESCALATED"),),
        max_revisions={FIX_STEP: 3},
    )
    engine = SimpleNamespace(
        _graph=graph,
        _code_loop=CodeLoopPolicy(max_fixes=3, hard_cap_fixes=6),
        _clock=lambda: now,
        _event=lambda run, kind, msg, **kw: events.append((kind, msg)),
    )
    run_exhausted = _make_run(stage="TESTING", revisions={FIX_STEP: 3})
    handle_fix_budget_exhausted(engine, run_exhausted, used=3, budget=3)
    assert "_handoffReport" in run_exhausted.context
    assert events[-1][0] == "WORKFLOW_ESCALATED"

    run_no_prog = _make_run(stage="TESTING", revisions={FIX_STEP: 2})
    escalate_no_progress(engine, run_no_prog, "Stalled twice")
    assert "_handoffReport" in run_no_prog.context
    assert "Stalled twice" in run_no_prog.context["_handoffReport"]["statusSummary"]
