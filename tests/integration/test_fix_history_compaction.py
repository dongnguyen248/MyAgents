from __future__ import annotations

import json
from datetime import UTC, datetime
from itertools import count
from typing import Any

from asf.agents.base import AgentRuntime
from asf.agents.fix import FixAgent, FixSettings
from asf.agents.fix.prompts import FixPrompts
from asf.contracts.models import (
    AgentMetadata,
    AgentRequest,
    AgentResult,
    Artifact,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    RunMetrics,
    ValidationResult,
)
from asf.orchestrator import AgentRegistry, CodeLoopPolicy, Orchestrator
from asf.storage.memory import InMemoryStore
from asf.tools.fake import InMemoryRepository
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef

_NOW = datetime(2026, 3, 1, tzinfo=UTC)


class _SpyGateway:
    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        content = self._replies.pop(0)
        return ModelResponse(
            content=content,
            model="fake",
            finish_reason="stop",
            usage=ModelUsage(prompt_tokens=20, completion_tokens=10),
        )


class _StubAgent:
    def __init__(self, agent_type: str, fn: Any) -> None:
        self._meta = AgentMetadata(
            id=f"agent-{agent_type}",
            name=agent_type,
            version="1",
            type=agent_type,
            status="IDLE",
            capabilities=[],
        )
        self._fn = fn

    def get_metadata(self) -> AgentMetadata:
        return self._meta

    def validate(self, request: AgentRequest) -> ValidationResult:
        del request
        return ValidationResult(valid=True, issues=[])

    def execute(self, request: AgentRequest) -> AgentResult:
        return self._fn(request)


def _defn() -> WorkflowDefinition:
    return WorkflowDefinition(
        id="wf-fix-hist",
        name="Fix History Workflow",
        version="1",
        steps=[
            WorkflowStepDef(
                id="spec",
                name="Spec",
                type="AGENT",
                stage="SPEC_PLANNING",
                agent_type="spec",
                requires_approval=False,
                produces=["SPEC"],
            ),
            WorkflowStepDef(
                id="plan",
                name="Plan",
                type="AGENT",
                stage="PLANNING",
                agent_type="plan",
                requires_approval=False,
                consumes=["SPEC"],
                produces=["PLAN"],
            ),
            WorkflowStepDef(
                id="task",
                name="Task",
                type="AGENT",
                stage="TASK_PLANNING",
                agent_type="task",
                requires_approval=False,
                consumes=["SPEC", "PLAN"],
                produces=["TASK"],
            ),
            WorkflowStepDef(
                id="impl",
                name="Implement",
                type="AGENT",
                stage="IMPLEMENTING",
                agent_type="implement",
                requires_approval=False,
                consumes=["SPEC", "PLAN", "TASK"],
                produces=["CODE"],
            ),
            WorkflowStepDef(
                id="review",
                name="Review",
                type="AGENT",
                stage="REVIEWING",
                agent_type="review",
                requires_approval=False,
                consumes=["CODE"],
                produces=["CODE_REVIEW"],
            ),
            WorkflowStepDef(
                id="test",
                name="Test",
                type="AGENT",
                stage="TESTING",
                agent_type="test",
                requires_approval=False,
                consumes=["CODE"],
                produces=["TEST_REPORT"],
            ),
        ],
    )


def test_three_round_fix_compacts_history_and_attaches_numbered_error_window() -> None:
    ids = count(1)
    repo = InMemoryRepository({"main": {"src/a.py": "def add(a, b):\n    return a - b\n"}})
    fix_replies = [
        json.dumps(
            {
                "changes": [
                    {
                        "path": "src/a.py",
                        "operation": "modify",
                        "content": "def add(a, b):\n    return a * b\n",
                    }
                ]
            }
        ),
        json.dumps(
            {
                "changes": [
                    {
                        "path": "src/a.py",
                        "operation": "modify",
                        "content": "def add(a, b):\n    return a / b\n",
                    }
                ]
            }
        ),
        json.dumps(
            {
                "changes": [
                    {
                        "path": "src/a.py",
                        "operation": "modify",
                        "content": "def add(a, b):\n    return a + b\n",
                    }
                ]
            }
        ),
    ]
    fix_gw = _SpyGateway(fix_replies)
    fix_agent = FixAgent(
        AgentRuntime(fix_gw, lambda: _NOW, lambda: f"fix-{next(ids)}"),
        repo,
        FixSettings(prompts=FixPrompts("Fix code"), edit_format="json", repair_attempts=0),
    )

    def _art_res(agent_type: str, art: Artifact, output: dict[str, Any]) -> AgentResult:
        return AgentResult(
            request_id="req-" + agent_type,
            agent_id=f"agent-{agent_type}",
            status="SUCCESS",
            output=output,
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    def spec_h(req: AgentRequest) -> AgentResult:
        res = _art_res(
            "spec",
            Artifact(
                id="spec-1",
                type="SPEC",
                name="SPEC.md",
                version="1",
                content={"format": "markdown", "text": "# Spec\n"},
                created_by="agent-spec",
                created_at=_NOW,
            ),
            {"summary": "s"},
        )
        return res.model_copy(update={"request_id": req.request_id})

    def plan_h(req: AgentRequest) -> AgentResult:
        res = _art_res(
            "plan",
            Artifact(
                id="plan-1",
                type="PLAN",
                name="PLAN.md",
                version="1",
                content={"format": "markdown", "text": "# Plan\n"},
                created_by="agent-plan",
                created_at=_NOW,
                metadata={"specArtifactId": "spec-1", "specVersion": "1"},
            ),
            {"summary": "p"},
        )
        return res.model_copy(update={"request_id": req.request_id})

    def task_h(req: AgentRequest) -> AgentResult:
        res = _art_res(
            "task",
            Artifact(
                id="task-1",
                type="TASK",
                name="TASK.json",
                version="1",
                content={
                    "format": "json",
                    "text": "Tasks",
                    "tasks": [
                        {
                            "id": "T1",
                            "title": "Add",
                            "milestoneRef": "M1",
                            "description": "Fix add",
                            "acceptanceCriteria": ["AC1"],
                            "dependsOn": [],
                            "expectedFiles": ["src/a.py"],
                            "verificationHint": "pytest -q",
                        }
                    ],
                },
                created_by="agent-task",
                created_at=_NOW,
                metadata={
                    "specArtifactId": "spec-1",
                    "specVersion": "1",
                    "planArtifactId": "plan-1",
                    "planVersion": "1",
                },
            ),
            {"summary": "t"},
        )
        return res.model_copy(update={"request_id": req.request_id})

    def impl_h(req: AgentRequest) -> AgentResult:
        res = _art_res(
            "implement",
            Artifact(
                id="code-1",
                type="CODE",
                name="CODE.json",
                version="1",
                content={
                    "text": "Initial code",
                    "changeSet": {
                        "changes": [
                            {
                                "path": "src/a.py",
                                "operation": "modify",
                                "content": "def add(a, b):\n    return a - b\n",
                            }
                        ]
                    },
                },
                created_by="agent-implement",
                created_at=_NOW,
                metadata={
                    "taskItemId": "T1",
                    "baseRef": "main",
                    "specArtifactId": "spec-1",
                    "specVersion": "1",
                    "planArtifactId": "plan-1",
                    "planVersion": "1",
                    "taskArtifactId": "task-1",
                    "taskVersion": "1",
                },
            ),
            {"summary": "i"},
        )
        return res.model_copy(update={"request_id": req.request_id})

    review_round = count(1)

    def review_h(req: AgentRequest) -> AgentResult:
        idx = next(review_round)
        code = next(a for a in req.artifacts if a.type == "CODE")
        verdict = "CHANGES_REQUESTED" if idx <= 3 else "APPROVE"
        findings = (
            [{"severity": "ERROR", "path": "src/a.py", "line": 2, "description": f"bug r{idx}"}]
            if verdict == "CHANGES_REQUESTED"
            else []
        )
        res = _art_res(
            "review",
            Artifact(
                id=f"rev-{idx}",
                type="CODE_REVIEW",
                name="CODE_REVIEW.md",
                version="1",
                content={
                    "format": "json",
                    "text": f"Review {idx}",
                    "review": {"verdict": verdict, "findings": findings},
                },
                created_by="agent-review",
                created_at=_NOW,
                metadata={
                    "taskItemId": "T1",
                    "baseRef": "main",
                    "specArtifactId": "spec-1",
                    "specVersion": "1",
                    "planArtifactId": "plan-1",
                    "planVersion": "1",
                    "taskArtifactId": "task-1",
                    "taskVersion": "1",
                    "codeArtifactId": code.id,
                    "codeVersion": code.version,
                },
            ),
            {"verdict": verdict},
        )
        return res.model_copy(update={"request_id": req.request_id})

    def test_h(req: AgentRequest) -> AgentResult:
        code = next(a for a in req.artifacts if a.type == "CODE")
        res = _art_res(
            "test",
            Artifact(
                id="tst-1",
                type="TEST_REPORT",
                name="TEST_REPORT.json",
                version="1",
                content={"format": "json", "report": {"verdict": "PASS", "summary": "ok"}},
                created_by="agent-test",
                created_at=_NOW,
                metadata={
                    "taskItemId": "T1",
                    "baseRef": "main",
                    "specArtifactId": "spec-1",
                    "specVersion": "1",
                    "planArtifactId": "plan-1",
                    "planVersion": "1",
                    "taskArtifactId": "task-1",
                    "taskVersion": "1",
                    "codeArtifactId": code.id,
                    "codeVersion": code.version,
                },
            ),
            {"verdict": "PASS"},
        )
        return res.model_copy(update={"request_id": req.request_id})

    registry = AgentRegistry()
    registry.register(_StubAgent("spec", spec_h))
    registry.register(_StubAgent("plan", plan_h))
    registry.register(_StubAgent("task", task_h))
    registry.register(_StubAgent("implement", impl_h))
    registry.register(_StubAgent("review", review_h))
    registry.register(_StubAgent("test", test_h))
    registry.register(fix_agent)
    store = InMemoryStore()
    orch = Orchestrator(
        definition=_defn(),
        registry=registry,
        store=store,
        clock=lambda: _NOW,
        new_id=lambda: f"id-{next(ids)}",
        code_loop=CodeLoopPolicy(max_fixes=4),
    )
    run = orch.start(
        task_id="T1",
        project_id="p1",
        inputs={"impl": {"taskItemId": "T1", "ref": "main"}},
        context={"project": {"id": "p1", "name": "P1", "configuration": {}}},
    )
    cur = orch.tick(run.id)
    while cur.state.stage not in ("COMPLETED", "FAILED", "CODE_FIX_ESCALATED"):
        cur = orch.tick(cur.id)
    assert cur.state.stage == "COMPLETED", (
        f"stage={cur.state.stage}, errors={[(e.code, e.message, e.details) for e in cur.errors]}"
    )
    assert len(fix_gw.requests) == 3
    payload_r3 = json.loads(fix_gw.requests[2].messages[1].content)
    assert len(payload_r3["attemptHistory"]) == 2
    assert payload_r3["errorContext"]["label"] == "Error context (read-only, numbered)"
    assert "002 | " in payload_r3["errorContext"]["windows"]["src/a.py:2"]
    fix_results = [r for r in store.get_execution(cur.id).results if r.agent_id == "agent-fix"]
    metrics = fix_results[-1].output.get("fixPromptMetrics")
    assert metrics is not None
    assert metrics["fix_history_compacted_rounds"] == 2
    assert metrics["fix_prompt_chars"] > 0
