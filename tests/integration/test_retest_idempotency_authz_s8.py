"""S8 integration tests: /escalation/retest idempotency (409) and hostPort sanitization."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

fastapi = pytest.importorskip("fastapi", reason="requires the api extra")
from fastapi.testclient import TestClient  # noqa: E402

from asf.api.app import create_app  # noqa: E402
from asf.api.demo import DemoFactoryService  # noqa: E402
from asf.api.service.review_state import _sanitize_host_port  # noqa: E402
from asf.approval.models import ApprovalPolicy  # noqa: E402
from asf.orchestrator.engine import Orchestrator  # noqa: E402
from asf.orchestrator.preflight_port import PreflightResult, record_preflight_escalation  # noqa: E402
from asf.orchestrator.registry import AgentRegistry  # noqa: E402
from asf.storage.memory import InMemoryStore  # noqa: E402
from asf.workflow.loader import load_workflow  # noqa: E402

pytestmark = pytest.mark.requires_api
_ROOT = Path(__file__).resolve().parents[2]


def test_retest_route_is_idempotent_409_and_enforces_operator_and_reason() -> None:
    defn = load_workflow(_ROOT / "workflow-definitions" / "software-development.yaml")
    engine = Orchestrator(
        defn,
        AgentRegistry(),
        clock=lambda: datetime.now(UTC),
        new_id=lambda: str(uuid4()),
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
    )
    service = DemoFactoryService(engine, projects={"p1": {"id": "p1", "name": "P1"}})
    service._drive_in_background = lambda _run_id: None
    app = create_app(service)
    client = TestClient(app)

    run = service.start_run(task_id="T1", project_id="p1", inputs={"spec": {"requirement": "x"}})
    record_preflight_escalation(
        engine,
        run.id,
        PreflightResult(
            ok=False,
            reason="ENV_FAILURE",
            message="Missing fastapi",
            missing_modules=("fastapi",),
            interpreter="python",
            interpreter_source="PATH",
        ),
    )

    assert (
        client.post(f"/runs/{run.id}/escalation/retest", json={"reason": "   "}).status_code == 422
    )
    first = client.post(
        f"/runs/{run.id}/escalation/retest",
        json={"reason": "Fixed env"},
        headers={"x-operator": "alice"},
    )
    assert first.status_code == 200
    second = client.post(
        f"/runs/{run.id}/escalation/retest",
        json={"reason": "Retry again"},
        headers={"x-operator": "alice"},
    )
    assert second.status_code == 409


def test_sanitize_host_port_strips_userinfo_and_query() -> None:
    assert _sanitize_host_port("https://user:pw@host.local:8443/v1?tok=1") == "host.local:8443"
    assert _sanitize_host_port("127.0.0.1:11434") == "127.0.0.1:11434"
