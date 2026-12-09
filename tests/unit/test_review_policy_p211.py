from __future__ import annotations

from datetime import UTC, datetime

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.agents.artifact_review.factory import build_artifact_review_agent
from asf.agents.base import AgentRuntime
from asf.api.service.reviews_view import run_reviews_view
from asf.contracts.models import AgentRequest, Artifact
from asf.orchestrator.engine import Orchestrator
from asf.orchestrator.registry import AgentRegistry
from asf.storage.memory import InMemoryStore
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def test_accept_with_warnings_escalates_when_open_blocker_remains() -> None:
    from tests.unit.test_ai_review_stage import GOOD_SPEC, Harness, gated, md, rc_reply

    steps = [gated("spec", "spec", "SPEC", [], max_revisions=1)]
    contents = {"spec": [md(GOOD_SPEC), md(GOOD_SPEC)]}
    harness = Harness(steps, replies=[rc_reply(), rc_reply("STILL_OPEN")], contents=contents)
    context = {
        "highRisk": True,
        "approval": {"overrides": {"onExhausted": "accept_with_warnings"}},
    }
    run = harness.start(context=context)
    run = harness.drive(run.id)
    assert run.state.stage == "SPEC_ESCALATED"


def test_resolved_blockers_are_excluded_from_round_counts() -> None:
    defn = WorkflowDefinition(
        id="wf-p211-counts",
        name="WF",
        version="1",
        steps=[
            WorkflowStepDef(
                id="spec",
                name="Spec",
                type="AGENT",
                stage="SPEC_DRAFT",
                agentType="spec",
                produces=["SPEC"],
                requiresApproval=False,
            )
        ],
    )
    reg = AgentRegistry()
    counter = 0

    def _new_id() -> str:
        nonlocal counter
        counter += 1
        return f"id-{counter}"

    orch = Orchestrator(defn, reg, store=InMemoryStore(), clock=lambda: NOW, new_id=_new_id)
    run = orch.start(task_id="t1", project_id="p1")
    with orch._edit(run.id) as edited:
        edited.artifact_history["rev-1"] = Artifact(
            id="rev-1",
            type="ARTIFACT_REVIEW",
            name="ARTIFACT_REVIEW.json",
            version="1",
            created_by="agent-artifact-review",
            created_at=NOW,
            content={
                "review": {
                    "summary": "All blockers resolved",
                    "findings": [
                        {
                            "id": "F1",
                            "severity": "BLOCKER",
                            "category": "scope",
                            "location": "Scope",
                            "problem": "Old blocker",
                            "required_change": "Fixed",
                            "status": "RESOLVED",
                        },
                        {
                            "id": "F2",
                            "severity": "MINOR",
                            "category": "style",
                            "location": "Intro",
                            "problem": "Minor wording",
                            "required_change": "Polish",
                            "status": "NEW",
                        },
                    ],
                }
            },
            metadata={
                "stage": "spec",
                "round": 2,
                "verdict": "APPROVE",
                "findingCounts": {"BLOCKER": 1, "MAJOR": 0, "MINOR": 1, "NIT": 0},
            },
        )
    view = run_reviews_view(orch.get(run.id))
    round_view = view["stages"][0]["rounds"][0]
    assert round_view["counts"]["BLOCKER"] == 0
    assert round_view["counts"]["MINOR"] == 1


def test_mechanical_failure_summary_names_failing_checks() -> None:
    from pathlib import Path

    from asf.configuration.platform import PlatformConfig

    runtime = AgentRuntime(
        models=type("GW", (), {"complete": lambda self, req: None})(),
        clock=lambda: NOW,
        new_id=lambda: "id-1",
    )
    agent = build_artifact_review_agent(runtime, PlatformConfig(), Path("templates"))
    req = AgentRequest(
        request_id="req-1",
        task_id="t1",
        project_id="p1",
        workflow_id="wf",
        agent_id="agent-artifact-review",
        input={"stage": "spec", "round": 1},
        artifacts=[
            Artifact(
                id="spec-1",
                type="SPEC",
                name="SPEC.md",
                version="1",
                created_by="agent-spec",
                created_at=NOW,
                content={"text": "# Incomplete spec\n"},
            )
        ],
    )
    res = agent.execute(req)
    assert res.status == "SUCCESS"
    review = res.artifacts[0].content["review"]
    assert "Failed checks:" in review["summary"]
    assert "SPEC" in review["summary"] or "missing" in review["summary"].lower()
