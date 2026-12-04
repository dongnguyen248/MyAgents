"""Tests for C4: CI escalation API routes, review_state ciReport, and ciHistory."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from asf.api.escalation_routes import register_retest_route
from asf.api.service.review_state import ci_history_field, escalation_waiting
from asf.contracts.models import Artifact
from asf.orchestrator.ci_escalation import CI_ESCALATED_STAGE
from asf.state_machine import RunState
from tests.unit.test_ci_feedback_c3 import _code_loop_definition, _make_orch

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


class _StubService:
    def __init__(self, engine: object) -> None:
        self._engine = engine
        self._projects = {"p1": {}}
        self._project_profiles: dict[str, dict[str, object]] = {}
        self.driven: list[str] = []

    def _operator_target(self, run_id: str) -> object:
        try:
            return self._engine.get(run_id)  # type: ignore[attr-defined]
        except Exception:
            raise KeyError(run_id) from None

    def _operator_call(self, _label: str, fn: object) -> dict[str, object]:
        edited = fn()  # type: ignore[operator]
        return {"id": edited.id, "stage": edited.state.stage}

    def _drive_in_background(self, run_id: str) -> None:
        self.driven.append(run_id)


def test_ci_routes_retrigger_and_send_to_fix_and_409_on_wrong_stage() -> None:
    orch = _make_orch(_code_loop_definition())
    run = orch.start(project_id="p1", task_id="t1")
    with orch._edit(run.id) as edited:
        edited.state = RunState(stage=CI_ESCALATED_STAGE, revisions={})

    svc = _StubService(orch)
    app = FastAPI()
    register_retest_route(app, svc)  # type: ignore[arg-type]
    client = TestClient(app)

    res = client.post(
        f"/runs/{run.id}/escalation/retrigger-ci",
        json={"reason": "Retry transient runner failure"},
        headers={"x-operator": "alice"},
    )
    assert res.status_code == 200
    assert res.json()["stage"] == "TESTING"
    assert svc.driven == [run.id]

    # Wrong stage -> 409
    res_conflict = client.post(
        f"/runs/{run.id}/escalation/send-ci-fix",
        json={"reason": "Try fix"},
    )
    assert res_conflict.status_code == 409

    # Put back at CI_ESCALATED and send to fix
    with orch._edit(run.id) as edited:
        edited.state = RunState(stage=CI_ESCALATED_STAGE, revisions={})
    res_fix = client.post(
        f"/runs/{run.id}/escalation/send-ci-fix",
        json={"reason": "Fix failing unit test"},
    )
    assert res_fix.status_code == 200
    assert res_fix.json()["stage"] == "CODE_FIX"


def test_review_state_exposes_ci_report_and_history() -> None:
    orch = _make_orch(_code_loop_definition())
    run = orch.start(project_id="p1", task_id="t1")
    with orch._edit(run.id) as edited:
        edited.state = RunState(stage=CI_ESCALATED_STAGE, revisions={})
        edited.artifacts["CODE"] = Artifact(
            id="c1",
            type="CODE",
            name="code",
            version="1",
            content={},
            created_by="a",
            created_at=NOW,
        )
        edited.artifacts["CI_REPORT"] = Artifact(
            id="ci1",
            type="CI_REPORT",
            name="CI failure report",
            version="1",
            content={
                "report": {
                    "commitSha": "a" * 40,
                    "pipelineUrl": "https://ci.example/1",
                    "classification": "CONFIG",
                    "evidence": ["yaml syntax error"],
                    "logsUnavailable": False,
                    "checks": [{"name": "lint", "conclusion": "failure"}],
                    "failedJobs": [{"id": "j1", "name": "lint", "logTail": "Bearer [REDACTED]"}],
                }
            },
            created_by="ci-gate",
            created_at=NOW,
        )
        edited.context["_ciHistory"] = [
            {"commitSha": "a" * 40, "classification": "CONFIG", "evidence": ["x"]}
        ]

    loaded = orch.get(run.id)
    waiting = escalation_waiting(loaded, None, {"stage": CI_ESCALATED_STAGE}, {"used": 0, "max": 2})
    assert waiting["budget"] is None
    assert waiting["suggestedActions"] == ["retrigger_ci", "recheck_ci", "send_to_fix", "cancel"]
    assert waiting["ciReport"]["classification"] == "CONFIG"
    assert ci_history_field(loaded)["ciHistory"][0]["classification"] == "CONFIG"
