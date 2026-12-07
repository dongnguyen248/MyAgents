from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asf.approval.models import ApprovalPolicy
from asf.common.constants.workflow import WORKFLOW_PROFILE_QUICK, WORKFLOW_PROFILE_QUICK_REVIEW
from asf.contracts.models import (
    AgentMetadata,
    AgentRequest,
    AgentResult,
    Artifact,
    RunMetrics,
)
from asf.orchestrator.code_loop import CodeLoopPolicy
from asf.orchestrator.engine import Orchestrator
from asf.orchestrator.registry import AgentRegistry
from asf.storage.memory import InMemoryStore
from asf.workflow.loader import load_workflow

_WF_DIR = Path(__file__).resolve().parents[2] / "workflow-definitions"


class _StubAgent:
    def __init__(self, agent_id: str, agent_type: str, handler: Any) -> None:
        self._meta = AgentMetadata(
            id=agent_id,
            name=agent_id,
            type=agent_type,
            version="1.0.0",
            status="IDLE",
            capabilities=[],
            configuration={},
        )
        self._handler = handler
        self.calls: list[AgentRequest] = []

    def get_metadata(self) -> AgentMetadata:
        return self._meta

    def validate(self, request: AgentRequest) -> Any:
        raise NotImplementedError

    def execute(self, request: AgentRequest) -> AgentResult:
        self.calls.append(request)
        return self._handler(request, self._meta.id)


def _ok_result(
    request: AgentRequest,
    agent_id: str,
    output: dict[str, Any],
    artifacts: list[Artifact],
) -> AgentResult:
    return AgentResult(
        request_id=request.request_id,
        agent_id=agent_id,
        status="SUCCESS",
        output=output,
        artifacts=artifacts,
        events=[],
        metrics=RunMetrics(duration_seconds=0.1, revision_count=0, attempt=1),
        errors=[],
    )


def _make_engine(
    *,
    fail_first_test: bool = False,
) -> tuple[Orchestrator, dict[str, _StubAgent]]:
    counter = iter(range(1, 500))
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

    def new_id() -> str:
        return f"id-{next(counter)}"

    def _forbidden(req: AgentRequest, aid: str) -> AgentResult:
        raise AssertionError(f"Planning agent {aid} must not be called in quick mode")

    def _code_meta(req: AgentRequest, *, revision_of: str | None = None) -> dict[str, Any]:
        by_type = {a.type: a for a in req.artifacts}
        meta: dict[str, Any] = {
            "baseRef": req.input["ref"],
            "taskItemId": req.input["taskItemId"],
        }
        for kind in ("SPEC", "PLAN", "TASK"):
            if kind in by_type:
                meta[kind.lower() + "ArtifactId"] = by_type[kind].id
                meta[kind.lower() + "Version"] = by_type[kind].version
        if revision_of is not None:
            meta["revisionOf"] = revision_of
        return meta

    def _implement(req: AgentRequest, aid: str) -> AgentResult:
        art = Artifact(
            id=new_id(),
            name="Code v1",
            type="CODE",
            version="1",
            created_by=aid,
            created_at=now,
            content={
                "changeSet": {
                    "changes": [{"path": "a.py", "operation": "modify", "content": "x = 1\n"}]
                }
            },
            metadata=_code_meta(req),
        )
        return _ok_result(req, aid, {"summary": "done"}, [art])

    def _fix(req: AgentRequest, aid: str) -> AgentResult:
        prev = next(a for a in req.artifacts if a.type == "CODE")
        art = Artifact(
            id=new_id(),
            name="Code v2",
            type="CODE",
            version=str(int(prev.version) + 1),
            created_by=aid,
            created_at=now,
            content={
                "changeSet": {
                    "changes": [{"path": "a.py", "operation": "modify", "content": "x = 2\n"}]
                }
            },
            metadata=_code_meta(req, revision_of=prev.id),
        )
        return _ok_result(req, aid, {"summary": "fixed"}, [art])

    test_count = {"n": 0}

    def _test(req: AgentRequest, aid: str) -> AgentResult:
        test_count["n"] += 1
        code = next(a for a in req.artifacts if a.type == "CODE")
        verdict = "FAIL" if fail_first_test and test_count["n"] == 1 else "PASS"
        meta = {
            **code.metadata,
            "codeArtifactId": code.id,
            "codeVersion": code.version,
        }
        art = Artifact(
            id=new_id(),
            name=f"Test Report {test_count['n']}",
            type="TEST_REPORT",
            version=str(test_count["n"]),
            created_by=aid,
            created_at=now,
            content={"report": {"verdict": verdict, "summary": verdict}},
            metadata=meta,
        )
        return _ok_result(req, aid, {"verdict": verdict}, [art])

    def _review(req: AgentRequest, aid: str) -> AgentResult:
        code = next(a for a in req.artifacts if a.type == "CODE")
        has_pass = any(
            a.type == "TEST_REPORT" and a.content.get("report", {}).get("verdict") == "PASS"
            for a in req.artifacts
        )
        meta = {
            **code.metadata,
            "codeArtifactId": code.id,
            "codeVersion": code.version,
        }
        art = Artifact(
            id=new_id(),
            name="Code Review",
            type="CODE_REVIEW",
            version="1",
            created_by=aid,
            created_at=now,
            content={"review": {"verdict": "APPROVE", "findings": []}},
            metadata=meta,
        )
        return _ok_result(req, aid, {"verdict": "APPROVE", "skipped": has_pass}, [art])

    stubs = {
        "spec": _StubAgent("agent-spec", "spec", _forbidden),
        "plan": _StubAgent("agent-plan", "plan", _forbidden),
        "task": _StubAgent("agent-task", "task", _forbidden),
        "implement": _StubAgent("agent-implement", "implement", _implement),
        "fix": _StubAgent("agent-fix", "fix", _fix),
        "test": _StubAgent("agent-test", "test", _test),
        "review": _StubAgent("agent-review", "review", _review),
    }
    registry = AgentRegistry()
    for stub in stubs.values():
        registry.register(stub)
    engine = Orchestrator(
        load_workflow(_WF_DIR / "software-development.yaml"),
        registry,
        clock=lambda: now,
        new_id=new_id,
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
        code_loop=CodeLoopPolicy(max_fixes=2),
    )
    from asf.orchestrator.workflow_catalog import register_workflows

    register_workflows(
        engine,
        (
            load_workflow(_WF_DIR / "quick-fix.yaml"),
            load_workflow(_WF_DIR / "quick-review.yaml"),
        ),
    )
    return engine, stubs


def test_quick_profile_skips_planning_and_review_and_completes() -> None:
    engine, stubs = _make_engine()
    run = engine.start(
        task_id="quick-1",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Fix a typo"}, "implement": {"ref": "master"}},
        context={"workflowProfile": WORKFLOW_PROFILE_QUICK, "title": "Fix typo"},
    )
    assert run.state.stage == "IMPLEMENTING"
    for _ in range(5):
        if run.state.stage == "COMPLETED":
            break
        run = engine.tick(run.id)
    assert run.state.stage == "COMPLETED"
    assert len(stubs["spec"].calls) == 0
    assert len(stubs["plan"].calls) == 0
    assert len(stubs["task"].calls) == 0
    assert len(stubs["review"].calls) == 0
    assert len(stubs["implement"].calls) == 1
    assert len(stubs["test"].calls) == 1


def test_quick_profile_routes_test_failure_to_fix_and_retests() -> None:
    engine, stubs = _make_engine(fail_first_test=True)
    run = engine.start(
        task_id="quick-2",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Fix logic"}, "implement": {"ref": "master"}},
        context={"workflowProfile": WORKFLOW_PROFILE_QUICK, "title": "Fix logic"},
    )
    for _ in range(10):
        if run.state.stage == "COMPLETED":
            break
        run = engine.tick(run.id)
    assert run.state.stage == "COMPLETED"
    assert len(stubs["fix"].calls) == 1
    assert len(stubs["test"].calls) == 2


def test_quick_review_runs_test_before_review_passing_report_to_review() -> None:
    engine, stubs = _make_engine()
    run = engine.start(
        task_id="quick-rev-1",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Refactor helper"}, "implement": {"ref": "master"}},
        context={"workflowProfile": WORKFLOW_PROFILE_QUICK_REVIEW, "title": "Refactor helper"},
    )
    for _ in range(10):
        if run.state.stage == "COMPLETED":
            break
        run = engine.tick(run.id)
    assert run.state.stage == "COMPLETED"
    assert len(stubs["spec"].calls) == 0
    assert len(stubs["plan"].calls) == 0
    assert len(stubs["task"].calls) == 0
    assert len(stubs["test"].calls) == 1
    assert len(stubs["review"].calls) == 1
    assert any(a.type == "TEST_REPORT" for a in stubs["review"].calls[0].artifacts)
