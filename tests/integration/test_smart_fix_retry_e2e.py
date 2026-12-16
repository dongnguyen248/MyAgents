from __future__ import annotations

from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from fastapi.testclient import TestClient

from asf.api.app import create_app
from asf.api.service import FactoryService
from asf.approval.models import ApprovalPolicy
from asf.approval.service import ApprovalService
from asf.configuration.project import ProjectProfile
from asf.contracts.models import Artifact
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.code_loop import ESCALATED_STAGE, FIX_STAGE, FIX_STEP, CodeLoopPolicy
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_budget import evaluate_test_failure, handle_fix_budget_exhausted
from asf.orchestrator.handoff_report import fix_progress_of, generate_handoff_report
from asf.orchestrator.quality_routing import _dispatch_triage
from asf.state_machine.graph import build_graph
from asf.state_machine.machine import RunState
from asf.storage.memory import InMemoryApprovalRepository
from asf.workflow.loader import load_workflow


def _report(rep_id: str, failed: list[str], passed: int) -> Artifact:
    lines = [f"FAILED {name} - AssertionError" for name in failed]
    lines.append(f"{len(failed)} failed, {passed} passed in 0.10s")
    return Artifact(
        id=rep_id,
        type="TEST_REPORT",
        name="TEST_REPORT.md",
        version="v1",
        created_by="agent-test",
        created_at=datetime(2026, 12, 10, tzinfo=UTC),
        content={
            "report": {
                "summary": "failed",
                "commands": [{"argv": ["pytest"], "exitCode": 1, "stdout": "\n".join(lines)}],
            }
        },
    )


def _code(cid: str, ver: str, content: str) -> Artifact:
    return Artifact(
        id=cid,
        type="CODE",
        name="CODE.json",
        version=ver,
        created_by="agent-fix",
        created_at=datetime(2026, 12, 10, tzinfo=UTC),
        content={
            "changeSet": {"changes": [{"path": "a.py", "operation": "modify", "content": content}]}
        },
    )


def _dummy_engine(policy: CodeLoopPolicy) -> SimpleNamespace:
    events: list[tuple[str, str, dict]] = []
    definition = load_workflow(Path("workflow-definitions/software-development.yaml"))
    return SimpleNamespace(
        _graph=build_graph(definition),
        _code_loop=policy,
        _clock=lambda: datetime(2026, 12, 10, tzinfo=UTC),
        _event=lambda run, kind, msg, metadata=None: events.append((kind, msg, metadata or {})),
        _request_fix=lambda run: events.append(("FIX_REQUESTED", "", {})),
        events=events,
    )


def _run(stage: str = "TESTING", revisions: dict[str, int] | None = None) -> WorkflowExecution:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    return WorkflowExecution(
        id="run-e2e-1",
        task_id="task-e2e",
        project_id="p1",
        state=RunState(stage=stage, revisions=revisions or {FIX_STEP: 0}),
        started_at=now,
        updated_at=now,
    )


def test_e2e_progress_extends_budget_to_hard_cap_then_escalates_with_report() -> None:
    policy = CodeLoopPolicy(max_fixes=2, hard_cap_fixes=4, stalled_stop_after=2)
    eng = _dummy_engine(policy)
    run = _run()

    r0 = _report("r0", [f"tests/t.py::t{i}" for i in range(8)], 0)
    run.artifact_history[r0.id] = r0
    assert evaluate_test_failure(eng, run, r0, policy) is None  # type: ignore[arg-type]

    for idx, remaining in enumerate((5, 3), start=1):
        run.state = RunState(stage="TESTING", revisions={FIX_STEP: idx})
        c = _code(f"c{idx}", f"v{idx}", f"v{idx}")
        run.artifacts["CODE"] = c
        run.artifact_history[c.id] = c
        rep = _report(f"r{idx}", [f"tests/t.py::t{i}" for i in range(remaining)], 8 - remaining)
        run.artifact_history[rep.id] = rep
        assert evaluate_test_failure(eng, run, rep, policy) is None  # type: ignore[arg-type]

    run.state = RunState(stage="TESTING", revisions={FIX_STEP: 2})
    handle_fix_budget_exhausted(eng, run, used=2, budget=2)  # type: ignore[arg-type]
    assert run.state.stage == FIX_STAGE
    assert run.state.revisions[FIX_STEP] == 3

    run.state = RunState(stage="TESTING", revisions={FIX_STEP: 4})
    handle_fix_budget_exhausted(eng, run, used=4, budget=2)  # type: ignore[arg-type]
    assert "_handoffReport" in run.context
    assert eng.events[-1][0] == "WORKFLOW_ESCALATED"


def test_e2e_regression_rolls_back_to_best_snapshot() -> None:
    policy = CodeLoopPolicy(max_fixes=3, hard_cap_fixes=6, rollback_on_regression=True)
    eng = _dummy_engine(policy)
    run = _run()

    c0 = _code("c0", "v0", "base")
    run.artifacts["CODE"] = c0
    run.artifact_history[c0.id] = c0
    r0 = _report("r0", ["tests/t.py::t1", "tests/t.py::t2"], 2)
    run.artifact_history[r0.id] = r0
    evaluate_test_failure(eng, run, r0, policy)  # type: ignore[arg-type]

    run.state = RunState(stage="TESTING", revisions={FIX_STEP: 1})
    c1 = _code("c1", "v1", "better")
    run.artifacts["CODE"] = c1
    run.artifact_history[c1.id] = c1
    r1 = _report("r1", ["tests/t.py::t1"], 3)
    run.artifact_history[r1.id] = r1
    evaluate_test_failure(eng, run, r1, policy)  # type: ignore[arg-type]

    run.state = RunState(stage="TESTING", revisions={FIX_STEP: 2})
    c2 = _code("c2", "v2", "regressed")
    run.artifacts["CODE"] = c2
    run.artifact_history[c2.id] = c2
    r2 = _report("r2", ["tests/t.py::t1", "tests/t.py::t2", "tests/t.py::t3"], 1)
    run.artifact_history[r2.id] = r2
    evaluate_test_failure(eng, run, r2, policy)  # type: ignore[arg-type]

    assert run.artifacts["CODE"].id == "c1"
    assert run.context["_fixAttempts"][-1]["rollback_note"]


def test_e2e_flaky_rerun_does_not_burn_fix_budget() -> None:
    policy = CodeLoopPolicy(max_fixes=3, hard_cap_fixes=6, flaky_retest_count=1)
    eng = _dummy_engine(policy)
    run = _run()
    run.context["_fixAttempts"] = [
        {"attempt": 1, "outcome": "PROGRESS", "error_signature": "AssertionError: flaky"}
    ]
    run.artifacts["CODE"] = _code("c1", "v1", "same")
    run.context["_baselineFingerprint"] = {
        "failed_tests": ["tests/t.py::t1"],
        "error_signature": "AssertionError: flaky",
    }
    r_same = _report("r1", ["tests/t.py::t1"], 2)
    _dispatch_triage(eng, run, r_same, policy)  # type: ignore[arg-type]
    assert run.state.revisions.get(FIX_STEP, 0) == 0


def test_e2e_operator_resume_rewind_and_legacy_run(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = count(1)
    definition = load_workflow(Path("workflow-definitions/software-development.yaml"))
    engine = Orchestrator(
        definition,
        AgentRegistry(),
        clock=lambda: datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
        new_id=lambda: f"run-child-{next(ids)}",
        approvals=ApprovalService(
            InMemoryApprovalRepository(), id_factory=lambda: f"app-{next(ids)}"
        ),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
        code_loop=CodeLoopPolicy(max_fixes=3, hard_cap_fixes=6),
    )
    profile = ProjectProfile.model_validate(
        {
            "id": "p1",
            "name": "P1",
            "technology": {"language": "python"},
            "workflow": "feature-dev",
            "repository": {"path": str(tmp_path)},
        }
    )
    service = FactoryService(engine, projects={"p1": profile})
    monkeypatch.setattr(service, "_drive_in_background", lambda run_id: None)

    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    legacy = WorkflowExecution(
        id="run-legacy",
        task_id="t-leg",
        project_id="p1",
        state=RunState(stage=ESCALATED_STAGE, revisions={FIX_STEP: 3}),
        definition=definition.to_contract(),
        settings=engine._settings(),
        artifacts={
            "SPEC": Artifact(
                id="s1",
                type="SPEC",
                name="SPEC.md",
                version="v1",
                created_by="agent-spec",
                content={"markdown": "# S"},
                created_at=now,
            )
        },
        context={},
        started_at=now,
        updated_at=now,
    )
    engine._runs[legacy.id] = legacy
    service._tracked.append(legacy.id)
    service._invalidate_runs_cache()

    view = service.get_workflow("run-legacy")
    assert view is not None
    assert view["fixAttempts"] == []
    assert "handoffReport" not in view
    assert fix_progress_of(legacy)["used"] == 3
    assert generate_handoff_report(legacy, "Legacy stop")["attemptsTimeline"] == []

    client = TestClient(create_app(service))
    rewind_resp = client.post(
        "/runs/run-legacy/escalation/rewind",
        json={"targetStage": "IMPLEMENTING", "reason": "Start clean"},
    )
    assert rewind_resp.status_code == 200
    child_id = rewind_resp.json()["id"]
    assert engine.get(child_id).context["parentRunId"] == "run-legacy"
