"""R6 tests: review policy escalation, accept_with_warnings, RESOLVED counts, and feedback."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.agents.artifact_review.prompts import Finding
from asf.agents.artifact_review.render import render_feedback
from asf.api.service.reviews_view import _compute_round_counts
from asf.approval.models import ApprovalPolicy
from asf.contracts.models import AgentMetadata, AgentRequest, AgentResult, Artifact, RunMetrics
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.storage.memory import InMemoryStore
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef

_NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class _FnAgent:
    def __init__(self, agent_id: str, agent_type: str, fn) -> None:
        self._meta = AgentMetadata(
            id=agent_id, name=agent_id, type=agent_type, version="1", status="IDLE"
        )
        self._fn = fn
        self._n = 0

    def get_metadata(self) -> AgentMetadata:
        return self._meta

    def execute(self, request: AgentRequest) -> AgentResult:
        self._n += 1
        return self._fn(request, self._n)


def _review_artifact(
    req: AgentRequest,
    *,
    round_num: int,
    findings: list[dict[str, str]],
    summary: str = "Review summary",
) -> Artifact:
    target = next(a for a in req.artifacts if a.type == "SPEC")
    return Artifact(
        id=f"rev-{round_num}",
        version="1",
        name="Review",
        type="ARTIFACT_REVIEW",
        created_by="agent-artifact-review",
        created_at=_NOW,
        metadata={
            "stage": "spec",
            "round": round_num,
            "verdict": "REQUEST_CHANGES",
            "reviewedArtifactId": target.id,
            "reviewedArtifactVersion": target.version,
        },
        content={
            "format": "json",
            "review": {
                "summary": summary,
                "findings": findings,
            },
        },
    )


def _build_gated_orch(findings_by_round: dict[int, list[dict[str, str]]], *, block_on: list[str]):
    spec_counter = [0]

    def spec_fn(req: AgentRequest, _n: int) -> AgentResult:
        spec_counter[0] += 1
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-spec",
            status="SUCCESS",
            output={},
            artifacts=[
                Artifact(
                    id=f"spec-{spec_counter[0]}",
                    version=str(spec_counter[0]),
                    name="Spec",
                    type="SPEC",
                    created_by="agent-spec",
                    created_at=_NOW,
                    content={"text": f"spec v{spec_counter[0]}"},
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        )

    def rev_fn(req: AgentRequest, n: int) -> AgentResult:
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-artifact-review",
            status="SUCCESS",
            output={"verdict": "REQUEST_CHANGES"},
            artifacts=[_review_artifact(req, round_num=n, findings=findings_by_round[n])],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        )

    defn = WorkflowDefinition(
        id="gated-r6",
        name="Gated R6",
        version="1",
        steps=[
            WorkflowStepDef(
                id="spec",
                name="Spec",
                type="AGENT",
                stage="SPEC",
                agent_type="spec",
                requires_approval=True,
                approval_mode="ai",
                max_revisions=2,
                produces=["SPEC"],
            )
        ],
    )
    reg = AgentRegistry()
    reg.register(_FnAgent("agent-spec", "spec", spec_fn))
    reg.register(_FnAgent("agent-artifact-review", "artifact-review", rev_fn))
    orch = Orchestrator(
        defn,
        reg,
        clock=lambda: _NOW,
        new_id=lambda: str(uuid4()),
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
    )
    run = orch.start(
        task_id="T1",
        project_id="p1",
        context={
            "approval": {
                "mode": "ai",
                "onExhausted": "accept_with_warnings",
                "blockOn": block_on,
                "maxRevisions": 2,
            }
        },
    )
    return orch, run


def test_open_blockers_at_round_2_escalates_despite_accept_with_warnings() -> None:
    def _blockers(round_num: int) -> list[dict[str, str]]:
        return [
            {
                "id": f"F-{i}",
                "severity": "BLOCKER",
                "category": "COMPLETENESS",
                "location": f"sec-{i}",
                "problem": f"Missing detail {i}",
                "required_change": f"Add detail {i}",
                "status": "NEW" if round_num == 1 else "STILL_OPEN",
            }
            for i in range(13)
        ]

    orch, run = _build_gated_orch(
        {1: _blockers(1), 2: _blockers(2)},
        block_on=["BLOCKER", "MAJOR"],
    )
    for _ in range(8):
        cur = orch.tick(run.id)
        if cur.state.stage in ("SPEC_ESCALATED", "COMPLETED"):
            break
    assert cur.state.stage == "SPEC_ESCALATED"


def test_minor_findings_at_round_2_accept_with_warnings() -> None:
    minors = [
        {
            "id": "F-1",
            "severity": "MINOR",
            "category": "CLARITY",
            "location": "sec-1",
            "problem": "Minor wording",
            "required_change": "Polish wording",
            "status": "NEW",
        }
    ]
    orch, run = _build_gated_orch(
        {1: minors, 2: minors},
        block_on=["BLOCKER", "MAJOR", "MINOR"],
    )
    for _ in range(8):
        cur = orch.tick(run.id)
        if cur.state.stage in ("SPEC_ESCALATED", "COMPLETED"):
            break
    assert cur.state.stage == "COMPLETED"
    assert any(
        obs.event is not None and obs.event.event_type == "AI_REVIEW_COMPLETED"
        for obs in cur.observations
    )


def test_resolved_findings_excluded_from_round_counts() -> None:
    findings = [
        {"severity": "BLOCKER", "status": "RESOLVED"},
        {"severity": "BLOCKER", "status": "NEW"},
        {"severity": "MAJOR", "status": "RESOLVED"},
        {"severity": "MAJOR", "status": "STILL_OPEN"},
    ]
    dummy_art = Artifact(
        id="r1",
        version="1",
        name="Review",
        type="ARTIFACT_REVIEW",
        created_by="agent-artifact-review",
        created_at=_NOW,
        content={},
    )
    counts = _compute_round_counts(findings, dummy_art)
    assert counts["BLOCKER"] == 1
    assert counts["MAJOR"] == 1


def test_mechanical_check_failure_names_included_in_producer_feedback() -> None:
    mechanical = Finding(
        id="MECH-001",
        severity="BLOCKER",
        category="SCOPE",
        location="expectedFiles[0]",
        problem="Path 'apps/dashboard/src/foo.ts' is outside allowed source roots.",
        required_change="Keep expectedFiles under src/ or tests/.",
        status="NEW",
        source="mechanical",
    )
    feedback = render_feedback([mechanical], [])
    assert "MECH-001" in feedback
    assert "expectedFiles[0]" in feedback
    assert "outside allowed source roots" in feedback
