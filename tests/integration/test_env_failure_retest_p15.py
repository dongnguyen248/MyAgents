from __future__ import annotations

from datetime import UTC, datetime

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from fastapi.testclient import TestClient

from asf.api.app import create_app
from asf.api.service import FactoryService
from asf.api.service.escalation_ops import (
    EscalationResume,
    resume_escalated_run,
    retest_escalated_run,
)
from asf.contracts.models import AgentResult, Artifact, RunMetrics
from asf.orchestrator.code_loop import ESCALATED_STAGE, FIX_STEP, TEST_ESCALATED_STAGE
from asf.state_machine.machine import RunState
from tests.unit.test_fix_diagnostics import (
    _approve_review,
    _build_orchestrator,
    _code_artifact,
    _start_run,
    _test_artifact,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _service_with(test_fn) -> tuple[FactoryService, dict]:
    orch, agents = _build_orchestrator(
        implement_fn=lambda req, _n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-implement",
            status="SUCCESS",
            output={},
            artifacts=[
                _code_artifact(
                    req,
                    artifact_id="code-1",
                    version="1",
                    changes=[{"path": "src/app.py", "operation": "create", "content": "x = 1\n"}],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        review_fn=_approve_review,
        test_fn=test_fn,
        fix_fn=lambda req, n: pytest.fail("Fix agent must not be called on ENV_FAILURE"),
    )
    return FactoryService(orch, projects={}), agents


def test_env_failure_escalates_and_retests_without_burning_fix_budget() -> None:
    def _test_fn(req, n: int) -> AgentResult:
        if n == 1:
            return AgentResult(
                request_id=req.request_id,
                agent_id="agent-test",
                status="SUCCESS",
                output={"verdict": "FAIL"},
                artifacts=[
                    _test_artifact(
                        req,
                        artifact_id="rep-1",
                        verdict="FAIL",
                        commands=[
                            {
                                "argv": ["python", "-m", "pytest", "-q"],
                                "exitCode": 2,
                                "stdout": "",
                                "stderr": "ModuleNotFoundError: No module named 'fastapi'",
                            }
                        ],
                    )
                ],
                metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
            )
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "PASS"},
            artifacts=[
                _test_artifact(
                    req,
                    artifact_id="rep-2",
                    verdict="PASS",
                    commands=[],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        )

    service, agents = _service_with(_test_fn)
    run = _start_run(service._engine)
    service.track(run.id)
    while service._engine.get(run.id).state.stage not in (TEST_ESCALATED_STAGE, "COMPLETED"):
        service._engine.tick(run.id)
    assert service._engine.get(run.id).state.stage == TEST_ESCALATED_STAGE
    assert agents["fix"].calls == 0

    client = TestClient(create_app(service))
    resp = client.post(
        f"/runs/{run.id}/escalation/retest",
        json={"reason": "installed api extra", "operator": "op"},
    )
    assert resp.status_code == 200
    while service._engine.get(run.id).state.stage != "COMPLETED":
        service._engine.tick(run.id)
    final = service._engine.get(run.id)
    assert final.state.stage == "COMPLETED"
    assert final.state.revisions.get(FIX_STEP, 0) == 0
    assert agents["fix"].calls == 0


def test_resume_on_code_fix_escalated_with_env_failure_blocks_and_suggests_retest() -> None:
    service, _ = _service_with(
        lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "PASS"},
            artifacts=[
                _test_artifact(
                    req,
                    artifact_id="rep-pass",
                    verdict="PASS",
                    commands=[],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        )
    )
    run = _start_run(service._engine)
    service.track(run.id)
    with service._engine._edit(run.id) as edited:
        edited.state = RunState(stage=ESCALATED_STAGE, revisions={FIX_STEP: 3})
        edited.artifacts["TEST_REPORT"] = Artifact(
            id="rep-env",
            type="TEST_REPORT",
            name="test-report",
            version="1",
            created_by="agent-test",
            created_at=NOW,
            content={
                "report": {
                    "verdict": "FAIL",
                    "commands": [
                        {
                            "argv": ["python", "-m", "pytest", "-q"],
                            "exitCode": 2,
                            "stdout": "",
                            "stderr": "ModuleNotFoundError: No module named 'fastapi'",
                        }
                    ],
                }
            },
        )
    with pytest.raises(ValueError, match="Fix the environment, then use Retest"):
        resume_escalated_run(service, EscalationResume(run_id=run.id, reason="try again"))

    retest_escalated_run(service, run.id, reason="env fixed", operator="op")
    assert service._engine.get(run.id).state.stage in ("TEST", "COMPLETED")
