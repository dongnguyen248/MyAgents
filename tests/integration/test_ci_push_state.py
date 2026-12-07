from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asf.approval.models import ApprovalPolicy
from asf.common.constants.workflow import (
    DELIVERY_MODE_MERGE_TARGET,
    DELIVERY_MODE_PULL_REQUEST,
    WORKFLOW_PROFILE_QUICK,
)
from asf.contracts.models import AgentMetadata, AgentRequest, AgentResult, Artifact, RunMetrics
from asf.orchestrator.ci_push_state import IntegrationContext
from asf.orchestrator.code_loop import CodeLoopPolicy
from asf.orchestrator.engine import Orchestrator
from asf.orchestrator.registry import AgentRegistry
from asf.storage.memory import InMemoryStore
from asf.workflow.loader import load_workflow

_WF_DIR = Path(__file__).resolve().parents[2] / "workflow-definitions"


class _Stub:
    def __init__(self, aid: str, atype: str, fn: Any) -> None:
        self._meta = AgentMetadata(
            id=aid,
            name=aid,
            type=atype,
            version="1.0.0",
            status="IDLE",
            capabilities=[],
            configuration={},
        )
        self._fn = fn

    def get_metadata(self) -> AgentMetadata:
        return self._meta

    def validate(self, request: AgentRequest) -> Any:
        raise NotImplementedError

    def execute(self, request: AgentRequest) -> AgentResult:
        return self._fn(request, self._meta.id)


def _ok(req: AgentRequest, aid: str, output: dict[str, Any], arts: list[Artifact]) -> AgentResult:
    return AgentResult(
        request_id=req.request_id,
        agent_id=aid,
        status="SUCCESS",
        output=output,
        artifacts=arts,
        events=[],
        metrics=RunMetrics(duration_seconds=0.1, revision_count=0, attempt=1),
        errors=[],
    )


def test_pull_request_mode_with_quick_runs_ci_and_merge_and_skips_post_test_integration() -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    seq = iter(range(1, 200))
    new_id = lambda: f"id-{next(seq)}"  # noqa: E731
    seen_actions: list[tuple[str, str | None]] = []
    resolver_called = {"count": 0}

    def _impl(req: AgentRequest, aid: str) -> AgentResult:
        by_type = {a.type: a for a in req.artifacts}
        meta = {
            "baseRef": req.input["ref"],
            "taskItemId": req.input["taskItemId"],
            "specArtifactId": by_type["SPEC"].id,
            "specVersion": by_type["SPEC"].version,
            "planArtifactId": by_type["PLAN"].id,
            "planVersion": by_type["PLAN"].version,
            "taskArtifactId": by_type["TASK"].id,
            "taskVersion": by_type["TASK"].version,
        }
        art = Artifact(
            id=new_id(),
            name="Code",
            type="CODE",
            version="1",
            created_by=aid,
            created_at=now,
            content={
                "changeSet": {
                    "changes": [{"path": "x.py", "operation": "modify", "content": "1\n"}]
                }
            },
            metadata=meta,
        )
        return _ok(req, aid, {"summary": "ok"}, [art])

    def _test(req: AgentRequest, aid: str) -> AgentResult:
        code = next(a for a in req.artifacts if a.type == "CODE")
        art = Artifact(
            id=new_id(),
            name="Test",
            type="TEST_REPORT",
            version="1",
            created_by=aid,
            created_at=now,
            content={"report": {"verdict": "PASS", "summary": "PASS"}},
            metadata={**code.metadata, "codeArtifactId": code.id, "codeVersion": code.version},
        )
        return _ok(req, aid, {"verdict": "PASS"}, [art])

    def _action(name: str) -> Any:
        def _run(req: AgentRequest) -> AgentResult:
            seen_actions.append((name, req.metadata.get("branchName")))
            return _ok(req, f"action:{name}", {"hosting": "configured"}, [])

        return _run

    reg = AgentRegistry()
    reg.register(_Stub("agent-implement", "implement", _impl))
    reg.register(_Stub("agent-test", "test", _test))
    engine = Orchestrator(
        load_workflow(_WF_DIR / "software-development.yaml"),
        reg,
        clock=lambda: now,
        new_id=new_id,
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
        code_loop=CodeLoopPolicy(max_fixes=1),
        actions={"run-pipeline": _action("run-pipeline"), "await-merge": _action("await-merge")},
    )
    from asf.orchestrator.workflow_catalog import register_workflows

    register_workflows(engine, (load_workflow(_WF_DIR / "quick-fix.yaml"),))

    def _resolver(_run: Any) -> IntegrationContext:
        resolver_called["count"] += 1
        raise AssertionError("post_test_integration must not run in pull-request mode")

    engine.configure_integration(resolver=_resolver)
    run = engine.start(
        task_id="pr-quick",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Fix X"}, "implement": {"ref": "master"}},
        context={
            "workflowProfile": WORKFLOW_PROFILE_QUICK,
            "deliveryMode": DELIVERY_MODE_PULL_REQUEST,
            "targetBranch": "master",
        },
    )
    for _ in range(8):
        if run.state.stage == "COMPLETED":
            break
        run = engine.tick(run.id)
    assert run.state.stage == "COMPLETED"
    assert [name for name, _ in seen_actions] == ["run-pipeline", "await-merge"]
    assert seen_actions[0][1] == seen_actions[1][1] == run.branch_name
    assert resolver_called["count"] == 0


def test_merge_target_mode_invokes_post_test_integration_without_pr_steps() -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    seq = iter(range(1, 200))
    new_id = lambda: f"id-{next(seq)}"  # noqa: E731
    resolver_called = {"count": 0}

    def _impl(req: AgentRequest, aid: str) -> AgentResult:
        by_type = {a.type: a for a in req.artifacts}
        meta = {
            "baseRef": req.input["ref"],
            "taskItemId": req.input["taskItemId"],
            "specArtifactId": by_type["SPEC"].id,
            "specVersion": by_type["SPEC"].version,
            "planArtifactId": by_type["PLAN"].id,
            "planVersion": by_type["PLAN"].version,
            "taskArtifactId": by_type["TASK"].id,
            "taskVersion": by_type["TASK"].version,
        }
        art = Artifact(
            id=new_id(),
            name="Code",
            type="CODE",
            version="1",
            created_by=aid,
            created_at=now,
            content={
                "changeSet": {
                    "changes": [{"path": "x.py", "operation": "modify", "content": "1\n"}]
                }
            },
            metadata=meta,
        )
        return _ok(req, aid, {"summary": "ok"}, [art])

    def _test(req: AgentRequest, aid: str) -> AgentResult:
        code = next(a for a in req.artifacts if a.type == "CODE")
        art = Artifact(
            id=new_id(),
            name="Test",
            type="TEST_REPORT",
            version="1",
            created_by=aid,
            created_at=now,
            content={"report": {"verdict": "PASS", "summary": "PASS"}},
            metadata={**code.metadata, "codeArtifactId": code.id, "codeVersion": code.version},
        )
        return _ok(req, aid, {"verdict": "PASS"}, [art])

    reg = AgentRegistry()
    reg.register(_Stub("agent-implement", "implement", _impl))
    reg.register(_Stub("agent-test", "test", _test))
    engine = Orchestrator(
        load_workflow(_WF_DIR / "software-development.yaml"),
        reg,
        clock=lambda: now,
        new_id=new_id,
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
        code_loop=CodeLoopPolicy(max_fixes=1),
    )
    from asf.orchestrator.workflow_catalog import register_workflows

    register_workflows(engine, (load_workflow(_WF_DIR / "quick-fix.yaml"),))

    def _resolver(_run: Any) -> IntegrationContext | None:
        resolver_called["count"] += 1
        return None

    engine.configure_integration(resolver=_resolver)
    run = engine.start(
        task_id="mt-quick",
        project_id="proj-1",
        inputs={"spec": {"requirement": "Fix Y"}, "implement": {"ref": "master"}},
        context={
            "workflowProfile": WORKFLOW_PROFILE_QUICK,
            "deliveryMode": DELIVERY_MODE_MERGE_TARGET,
            "targetBranch": "master",
        },
    )
    run = engine.tick(run.id)  # implement -> TESTING
    run = engine.tick(run.id)  # test PASS -> calls resolver (returns None -> FAILED)
    assert resolver_called["count"] == 1
    assert run.state.stage == "FAILED"
