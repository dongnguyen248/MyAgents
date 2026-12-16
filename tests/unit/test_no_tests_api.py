"""Item 5 HTTP surface: the two TEST_ESCALATED operator decisions.

Runs are parked at TEST_ESCALATED by direct state injection (the
operator-controls idiom); the engine-level behaviour is covered by
tests/integration/test_no_tests_operator.py.
"""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from fastapi.testclient import TestClient

from asf.api.app import create_app
from asf.api.demo import build_demo
from asf.orchestrator.code_loop import TEST_ESCALATED_STAGE
from asf.state_machine.machine import RunState

REASON = "Docs-only change; the real suite lives elsewhere"


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    service, engine, store = build_demo(tmp_path_factory.mktemp("no-tests"), ephemeral=True)
    return service, engine, store


@pytest.fixture(scope="module")
def client(demo):
    service, _engine, _store = demo
    return TestClient(create_app(service))


def _parked_run(
    service,
    engine,
    *,
    reason: str | None = "NO_TESTS",
    report_verdict: str | None = "NO_TESTS",
    in_history_only: bool = False,
) -> str:
    from datetime import UTC, datetime

    from asf.contracts.models import Artifact

    run = service.start_run(
        "task-no-tests",
        "vhpc",
        inputs={"spec": {"requirement": "Write the docs"}},
        context={"approval": {"overrides": {"mode": "human"}}},
    )
    service.wait_for_drives(timeout=10)
    with engine._edit(run.id) as stored:
        stored.state = RunState(stage=TEST_ESCALATED_STAGE, revisions={})
        stored.approval_id = None
        if report_verdict is not None:
            report_payload: dict[str, object] = {"commands": []}
            if report_verdict != "__OMIT__":
                report_payload["verdict"] = report_verdict
            rep = Artifact(
                id=f"rep-{run.id}",
                type="TEST_REPORT",
                name="Test report",
                version="1",
                content={"format": "json", "report": report_payload},
                created_by="agent-test",
                created_at=datetime(2026, 11, 2, tzinfo=UTC),
            )
            stored.artifact_history[rep.id] = rep
            if not in_history_only:
                stored.artifacts["TEST_REPORT"] = rep
        if reason is not None:
            engine._event(
                stored,
                "WORKFLOW_ESCALATED",
                f"Test stopped ({reason})",
                metadata={"reason": reason},
            )
    service._invalidate_runs_cache()
    return run.id


def test_skip_tests_requires_a_reason(client, demo):
    service, engine, _store = demo
    run_id = _parked_run(service, engine)
    assert client.post(f"/runs/{run_id}/escalation/skip-tests", json={}).status_code == 422
    assert (
        client.post(f"/runs/{run_id}/escalation/skip-tests", json={"reason": "   "}).status_code
        == 422
    )


def test_skip_tests_records_the_decision(client, demo):
    service, engine, _store = demo
    run_id = _parked_run(service, engine)
    response = client.post(
        f"/runs/{run_id}/escalation/skip-tests",
        json={"reason": REASON},
        headers={"X-Operator": "dong"},
    )
    assert response.status_code == 200
    service.wait_for_drives(timeout=10)
    decision = engine.get(run_id).context["testDecision"]
    assert decision["action"] == "skip"
    assert decision["reason"] == REASON
    assert decision["operator"] == "dong"


def test_replace_test_commands_validates_before_storing(client, demo):
    service, engine, _store = demo
    run_id = _parked_run(service, engine)
    bad = client.post(
        f"/runs/{run_id}/escalation/test-commands",
        json={"commands": [[r"C:\tools\pytest.exe", "-q"]]},
    )
    assert bad.status_code == 422
    assert "testDecision" not in engine.get(run_id).context
    good = client.post(
        f"/runs/{run_id}/escalation/test-commands",
        json={"commands": [["python", "-m", "pytest", "-q"]]},
        headers={"X-Operator": "dong"},
    )
    assert good.status_code == 200
    service.wait_for_drives(timeout=10)
    run = engine.get(run_id)
    assert run.context["project"]["testCommands"] == [["python", "-m", "pytest", "-q"]]
    assert run.context["testDecision"]["action"] == "replace"


def test_decisions_are_conflicts_away_from_the_test_stop(client, demo):
    service, engine, _store = demo
    run = service.start_run(
        "task-no-tests-other",
        "vhpc",
        inputs={"spec": {"requirement": "Write the docs"}},
        context={"approval": {"overrides": {"mode": "human"}}},
    )
    service.wait_for_drives(timeout=10)
    assert engine.get(run.id).state.stage != TEST_ESCALATED_STAGE
    skip = client.post(f"/runs/{run.id}/escalation/skip-tests", json={"reason": REASON})
    assert skip.status_code == 409
    replace = client.post(
        f"/runs/{run.id}/escalation/test-commands",
        json={"commands": [["pytest", "-q"]]},
    )
    assert replace.status_code == 409


def test_decisions_on_a_missing_run_are_404(client):
    assert (
        client.post("/runs/nope/escalation/skip-tests", json={"reason": REASON}).status_code == 404
    )
    assert (
        client.post(
            "/runs/nope/escalation/test-commands",
            json={"commands": [["pytest", "-q"]]},
        ).status_code
        == 404
    )


def test_skip_tests_run_scope_records_the_standing_decision(client, demo):
    service, engine, _store = demo
    run_id = _parked_run(service, engine)
    response = client.post(
        f"/runs/{run_id}/escalation/skip-tests",
        json={"reason": REASON, "scope": "run"},
        headers={"X-Operator": "dong"},
    )
    assert response.status_code == 200
    service.wait_for_drives(timeout=10)
    context = engine.get(run_id).context
    standing = context["testSkipRemaining"]
    assert standing["reason"] == REASON
    assert standing["operator"] == "dong"
    assert context["testDecisions"][0]["action"] == "skip"


def test_skip_tests_rejects_an_unknown_scope(client, demo):
    service, engine, _store = demo
    run_id = _parked_run(service, engine)
    response = client.post(
        f"/runs/{run_id}/escalation/skip-tests",
        json={"reason": REASON, "scope": "project"},
    )
    assert response.status_code == 422
    assert "testSkipRemaining" not in engine.get(run_id).context


def test_skip_tests_run_scope_still_requires_a_reason(client, demo):
    service, engine, _store = demo
    run_id = _parked_run(service, engine)
    response = client.post(f"/runs/{run_id}/escalation/skip-tests", json={"scope": "run"})
    assert response.status_code == 422


def test_skip_tests_fail_closed_when_reason_missing_or_report_inconsistent(client, demo):
    from asf.orchestrator.test_ops import SkipRequest, skip_tests

    service, engine, _store = demo

    # 1) Missing escalation reason at TEST_ESCALATED -> 409 (fail-closed)
    missing_reason_id = _parked_run(service, engine, reason=None)
    res_missing = client.post(
        f"/runs/{missing_reason_id}/escalation/skip-tests",
        json={"reason": REASON},
    )
    assert res_missing.status_code == 409
    assert engine.get(missing_reason_id).state.stage == TEST_ESCALATED_STAGE

    # 2) Missing TEST_REPORT even with NO_TESTS reason -> 409 and ValueError (fail-closed)
    missing_report_id = _parked_run(service, engine, reason="NO_TESTS", report_verdict=None)
    assert (
        client.post(
            f"/runs/{missing_report_id}/escalation/skip-tests",
            json={"reason": REASON},
        ).status_code
        == 409
    )
    with pytest.raises(ValueError, match="without a verified NO_TESTS TEST_REPORT"):
        skip_tests(engine, SkipRequest(run_id=missing_report_id, reason=REASON))

    # 3) Invalid/missing verdict in TEST_REPORT -> 409 (fail-closed)
    for bad_verdict in ("UNKNOWN", "__OMIT__", "FAIL"):
        bad_id = _parked_run(service, engine, reason="NO_TESTS", report_verdict=bad_verdict)
        assert (
            client.post(
                f"/runs/{bad_id}/escalation/skip-tests",
                json={"reason": REASON},
            ).status_code
            == 409
        )
        assert engine.get(bad_id).state.stage == TEST_ESCALATED_STAGE

    # 4) Legacy run: TEST_REPORT(NO_TESTS) in artifact_history + NO_TESTS reason -> 200 OK
    legacy_id = _parked_run(
        service, engine, reason="NO_TESTS", report_verdict="NO_TESTS", in_history_only=True
    )
    assert (
        client.post(
            f"/runs/{legacy_id}/escalation/skip-tests",
            json={"reason": REASON},
        ).status_code
        == 200
    )


def test_env_failure_blocks_skip_tests_and_allows_retest_or_replace(client, demo):
    from datetime import UTC, datetime

    from asf.contracts.models import Artifact

    service, engine, _store = demo
    run_id = _parked_run(service, engine)
    with engine._edit(run_id) as stored:
        stored.artifacts["TEST_REPORT"] = Artifact(
            id="rep-env-1",
            type="TEST_REPORT",
            name="Test report",
            version="1",
            content={
                "format": "json",
                "report": {
                    "verdict": "FAIL",
                    "commands": [
                        {
                            "argv": ["pytest", "-q"],
                            "exitCode": 2,
                            "stdout": "",
                            "stderr": "ModuleNotFoundError: No module named 'fastapi'",
                        }
                    ],
                },
                "text": "FAIL",
            },
            created_by="agent-test",
            created_at=datetime(2026, 11, 2, tzinfo=UTC),
        )
        engine._event(
            stored,
            "WORKFLOW_ESCALATED",
            "Environment/baseline test failure in 'pytest -q'",
            metadata={"reason": "ENV_FAILURE"},
        )
    service._invalidate_runs_cache()

    detail = client.get(f"/workflows/{run_id}").json()
    waiting = detail["waiting"]
    assert waiting["escalationReason"] == "ENV_FAILURE"
    assert "skip_tests" not in waiting["suggestedActions"]
    assert "resume" in waiting["suggestedActions"]
    assert "replace_test_commands" in waiting["suggestedActions"]

    skip_res = client.post(
        f"/runs/{run_id}/escalation/skip-tests",
        json={"reason": "trying to bypass fail"},
    )
    assert skip_res.status_code == 409
    assert engine.get(run_id).state.stage == TEST_ESCALATED_STAGE

    replace_res = client.post(
        f"/runs/{run_id}/escalation/test-commands",
        json={"commands": [["pytest", "-k", "unit"]], "reason": "use fixed command"},
    )
    assert replace_res.status_code == 200
    assert engine.get(run_id).state.stage != TEST_ESCALATED_STAGE

    run_id_2 = _parked_run(service, engine)
    with engine._edit(run_id_2) as stored:
        engine._event(
            stored,
            "WORKFLOW_ESCALATED",
            "Environment failure",
            metadata={"reason": "ENV_FAILURE"},
        )
    service._invalidate_runs_cache()
    resume_res = client.post(
        f"/runs/{run_id_2}/escalation/resume",
        json={"reason": "installed missing dependency"},
    )
    assert resume_res.status_code == 200
    assert engine.get(run_id_2).state.stage != TEST_ESCALATED_STAGE
