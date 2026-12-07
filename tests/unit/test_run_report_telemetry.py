from __future__ import annotations

from datetime import UTC, datetime, timedelta

from asf.contracts.models import AgentResult, RunMetrics
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.run_report import build_run_report, build_run_telemetry
from asf.state_machine.machine import RunState


def _sample_run(
    *,
    profile: str,
    delivery: str | None,
    results: list[AgentResult] | None = None,
) -> WorkflowExecution:
    started = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
    finished = started + timedelta(seconds=12.5)
    return WorkflowExecution(
        id="run-1",
        task_id="t-1",
        project_id="p-1",
        state=RunState(stage="COMPLETED"),
        context={"workflowProfile": profile, "deliveryMode": delivery},
        results=results or [],
        started_at=started,
        updated_at=finished,
        finished_at=finished,
    )


def test_quick_telemetry_marks_planning_and_review_skipped() -> None:
    run = _sample_run(
        profile="quick",
        delivery="direct-push",
        results=[
            AgentResult(
                request_id="r1",
                agent_id="agent-implement",
                status="SUCCESS",
                output={},
                artifacts=[],
                events=[],
                metrics=RunMetrics(duration_seconds=5.0, revision_count=0, attempt=1),
                errors=[],
            ),
        ],
    )
    tel = build_run_telemetry(run)
    assert tel == {
        "workflowProfile": "quick",
        "deliveryMode": "direct-push",
        "totalModelCalls": 1,
        "planningSkipped": True,
        "reviewSkipped": True,
        "durationSeconds": 12.5,
    }
    report = build_run_report(run)
    assert report["telemetry"] == tel


def test_quick_review_telemetry_detects_skipped_review_fast_path() -> None:
    run = _sample_run(
        profile="quick-review",
        delivery="merge-target",
        results=[
            AgentResult(
                request_id="r2",
                agent_id="agent-review",
                status="SUCCESS",
                output={"verdict": "APPROVE", "skipped": True},
                artifacts=[],
                events=[],
                metrics=RunMetrics(duration_seconds=0.1, revision_count=0, attempt=1),
                errors=[],
            ),
        ],
    )
    tel = build_run_telemetry(run)
    assert tel["planningSkipped"] is True
    assert tel["reviewSkipped"] is True
