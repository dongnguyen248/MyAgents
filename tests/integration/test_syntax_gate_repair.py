from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from asf.agents.base import AgentRuntime
from asf.agents.fix import FixAgent, FixSettings
from asf.agents.fix.prompts import FixPrompts
from asf.agents.implement.agent import ImplementAgent, ImplementSettings
from asf.agents.implement.prompts import ImplementPrompts
from asf.contracts.models import (
    AgentMetadata,
    Artifact,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    ValidationResult,
)
from asf.models.errors import ModelGatewayError
from asf.orchestrator import AgentRegistry, CodeLoopPolicy, Orchestrator
from asf.storage.memory import InMemoryStore
from asf.tools.fake import InMemoryRepository
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.unit.implement_helpers import (
    T_AWARE,
    counter_id,
    make_implement_request,
    make_valid_changeset_reply,
)

_FAKE_SECRET = "ghp_123456789012345678901234567890123456"


class _SpyGateway:
    def __init__(self, actions: list[Any]) -> None:
        self._actions = list(actions)
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if not self._actions:
            raise AssertionError("Unexpected extra gateway call")
        action = self._actions.pop(0)
        if isinstance(action, BaseException):
            raise action
        if isinstance(action, ModelResponse):
            return action
        return ModelResponse(
            content=str(action),
            model="fake",
            finish_reason="stop",
            usage=ModelUsage(prompt_tokens=10, completion_tokens=5),
        )


class _StubWorkflowAgent:
    def __init__(self, agent_type: str, result_factory: Any) -> None:
        self._meta = AgentMetadata(
            id=f"agent-{agent_type}",
            name=agent_type,
            version="1",
            type=agent_type,
            status="IDLE",
            capabilities=[],
        )
        self._result_factory = result_factory

    def get_metadata(self) -> AgentMetadata:
        return self._meta

    def validate(self, request: Any) -> ValidationResult:
        return ValidationResult(valid=True, issues=[])

    def execute(self, request: Any) -> Any:
        return self._result_factory(request)


def _project_ctx(mode: str, exclude_paths: list[str] | None = None) -> dict[str, Any]:
    return {
        "id": "p1",
        "name": "P1",
        "configuration": {
            "syntaxGate": {
                "mode": mode,
                "excludePaths": exclude_paths or [],
            }
        },
    }


def _impl_agent(
    gateway: Any,
    *,
    repo: InMemoryRepository | None = None,
    edit_format: str = "json",
    repair_attempts: int = 0,
) -> ImplementAgent:
    return ImplementAgent(
        AgentRuntime(gateway, lambda: T_AWARE, counter_id("impl-")),
        repo or InMemoryRepository(),
        ImplementSettings(
            prompts=ImplementPrompts("Return code"),
            edit_format=edit_format,
            repair_attempts=repair_attempts,
        ),
    )


def _fix_agent(
    gateway: Any,
    *,
    repo: InMemoryRepository | None = None,
    edit_format: str = "json",
    repair_attempts: int = 0,
) -> FixAgent:
    return FixAgent(
        AgentRuntime(gateway, lambda: T_AWARE, counter_id("fix-")),
        repo or InMemoryRepository(),
        FixSettings(
            prompts=FixPrompts("Return replacement"),
            edit_format=edit_format,
            repair_attempts=repair_attempts,
        ),
    )


def _assert_invariant(sg: dict[str, Any]) -> None:
    assert sg["detected"] == sg["repaired"] + sg["failed"]
    assert sg["checkDurationMs"] >= 0
    assert sg["filesChecked"] >= 1


def _describe_run(store: InMemoryStore, run_id: str) -> str:
    persisted = store.get_execution(run_id)
    if persisted is None:
        return f"run={run_id} <missing>"
    parts = [f"stage={persisted.state.stage}"]
    if persisted.errors:
        run_errs = [(e.code, e.message, e.details) for e in persisted.errors]
        parts.append(f"run_errors={run_errs}")
    for res in persisted.results:
        errs = [(e.code, e.message, e.details) for e in res.errors]
        parts.append(f"result(agent={res.agent_id}, status={res.status}, errors={errs})")
    return " | ".join(parts)


def test_telemetry_invariant_clean() -> None:
    good = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}]
    )
    gw_clean = _SpyGateway([good])
    res_clean = _impl_agent(gw_clean).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=["src/a.py"])
    )
    assert res_clean.status == "SUCCESS"
    sg_clean = res_clean.output["syntaxGate"]
    assert sg_clean["mode"] == "enforce"
    assert sg_clean["checked"] == 1
    assert sg_clean["detected"] == 0
    assert sg_clean["repaired"] == 0
    assert sg_clean["failed"] == 0
    _assert_invariant(sg_clean)


def test_telemetry_invariant_repair_success() -> None:
    bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    good = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f():\n    return 1\n"}]
    )
    gw_rep = _SpyGateway([bad, good])
    res_rep = _impl_agent(gw_rep, repair_attempts=0).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=["src/a.py"])
    )
    assert res_rep.status == "SUCCESS"
    assert len(gw_rep.requests) == 2
    assert gw_rep.requests[1].metadata.get("syntaxRepair") is True
    sg_rep = res_rep.output["syntaxGate"]
    assert sg_rep["mode"] == "enforce"
    assert sg_rep["checked"] == 1
    assert sg_rep["detected"] == 1
    assert sg_rep["repaired"] == 1
    assert sg_rep["failed"] == 0
    _assert_invariant(sg_rep)


def test_telemetry_invariant_still_invalid_and_post_repair_validation_failure() -> None:
    bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    gw_bad = _SpyGateway([bad, bad])
    res_bad = _impl_agent(gw_bad, repair_attempts=0).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=["src/a.py"])
    )
    assert res_bad.status == "FAILED"
    assert len(gw_bad.requests) == 2
    sg_bad = res_bad.errors[0].details["syntaxGate"]
    assert sg_bad["detected"] == 1
    assert sg_bad["repaired"] == 0
    assert sg_bad["failed"] == 1
    _assert_invariant(sg_bad)

    out_of_scope = make_valid_changeset_reply(
        changes=[{"path": "src/other.py", "operation": "create", "content": "x = 1\n"}]
    )
    gw_scope = _SpyGateway([bad, out_of_scope])
    res_scope = _impl_agent(gw_scope, repair_attempts=0).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=["src/a.py"])
    )
    assert res_scope.status == "FAILED"
    assert len(gw_scope.requests) == 2
    sg_scope = res_scope.errors[0].details["syntaxGate"]
    assert sg_scope["detected"] == 1
    assert sg_scope["repaired"] == 0
    assert sg_scope["failed"] == 1
    _assert_invariant(sg_scope)


@pytest.mark.parametrize(
    "failure_action",
    [
        ModelGatewayError("LLM_TIMEOUT", "timed out"),
        "not valid json at all",
        RuntimeError("boom mid-repair"),
        asyncio.CancelledError(),
    ],
    ids=["timeout", "unparseable", "runtime-error", "cancelled"],
)
def test_telemetry_invariant_on_repair_call_failures_and_cancel(
    failure_action: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    gw = _SpyGateway([bad, failure_action])
    req = make_implement_request(
        project_context=_project_ctx("enforce"), expected_files=["src/a.py"]
    )
    caplog.set_level(logging.INFO)
    if isinstance(failure_action, asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            _impl_agent(gw, repair_attempts=0).execute(req)
        gate_records = [r for r in caplog.records if hasattr(r, "syntax_gate")]
        assert len(gate_records) >= 1
        sg_rec = gate_records[-1].syntax_gate
        assert sg_rec["detected"] == 1
        assert sg_rec["repaired"] == 0
        assert sg_rec["failed"] == 1
        assert sg_rec["detected"] == sg_rec["repaired"] + sg_rec["failed"]
        return

    res = _impl_agent(gw, repair_attempts=0).execute(req)
    assert res.status == "FAILED"
    assert len(gw.requests) == 2
    sg = res.errors[0].details.get("syntaxGate")
    assert sg is not None
    assert sg["detected"] == 1
    assert sg["repaired"] == 0
    assert sg["failed"] == 1
    _assert_invariant(sg)


def test_secret_with_syntax_error_never_triggers_syntax_repair() -> None:
    secret_bad = make_valid_changeset_reply(
        changes=[
            {
                "path": "src/a.py",
                "operation": "create",
                "content": f"KEY = '{_FAKE_SECRET}'\ndef f()\n",
            }
        ]
    )
    gw = _SpyGateway([secret_bad])
    res = _impl_agent(gw, repair_attempts=0).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=["src/a.py"])
    )
    assert res.status == "FAILED"
    assert len(gw.requests) == 1
    assert "secretIssues" in res.errors[0].details


def test_secret_with_syntax_error_never_triggers_repair_with_budget_one() -> None:
    secret_bad = make_valid_changeset_reply(
        changes=[
            {
                "path": "src/a.py",
                "operation": "create",
                "content": f"KEY = '{_FAKE_SECRET}'\ndef f()\n",
            }
        ]
    )
    gw = _SpyGateway([secret_bad])
    res = _impl_agent(gw, repair_attempts=1).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=["src/a.py"])
    )
    assert res.status == "FAILED"
    assert len(gw.requests) == 1
    details = res.errors[0].details
    assert "secretIssues" in details
    assert "syntaxIssues" not in details
    assert "syntaxGate" not in details


def test_fix_agent_secret_with_syntax_error_never_triggers_repair() -> None:
    setup_reply = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}]
    )
    base_req = make_implement_request(
        project_context=_project_ctx("off"), expected_files=["src/a.py"]
    )
    impl_res = _impl_agent(_SpyGateway([setup_reply])).execute(base_req)
    assert impl_res.status == "SUCCESS"
    code = impl_res.artifacts[0]
    review = Artifact(
        id="rev-fix-sec",
        type="CODE_REVIEW",
        name="CODE_REVIEW.md",
        version="1",
        content={
            "format": "json",
            "text": "Changes requested",
            "review": {"findings": [], "verdict": "CHANGES_REQUESTED"},
        },
        created_by="agent-review",
        created_at=T_AWARE,
        metadata={"codeArtifactId": code.id, "codeVersion": code.version, "taskItemId": "T1"},
    )
    fix_req = make_implement_request(
        project_context=_project_ctx("enforce"), expected_files=["src/a.py"]
    ).model_copy(update={"agent_id": "agent-fix", "artifacts": [*base_req.artifacts, code, review]})
    secret_bad = make_valid_changeset_reply(
        changes=[
            {
                "path": "src/a.py",
                "operation": "create",
                "content": f"KEY = '{_FAKE_SECRET}'\ndef f()\n",
            }
        ]
    )
    gw = _SpyGateway([secret_bad])
    res = _fix_agent(gw, repair_attempts=1).execute(fix_req)
    assert res.status == "FAILED"
    assert len(gw.requests) == 1
    details = res.errors[0].details
    assert "secretIssues" in details
    assert "syntaxIssues" not in details
    assert "syntaxGate" not in details


def test_denied_path_with_syntax_error_never_triggers_syntax_repair() -> None:
    denied_bad = make_valid_changeset_reply(
        changes=[{"path": ".env.py", "operation": "create", "content": "def f()\n"}]
    )
    gw_zero = _SpyGateway([denied_bad])
    res_zero = _impl_agent(gw_zero, repair_attempts=0).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=[".env.py"])
    )
    assert res_zero.status == "FAILED"
    assert len(gw_zero.requests) == 1
    assert "deniedPaths" in res_zero.errors[0].details
    sg_zero = res_zero.errors[0].details["syntaxGate"]
    assert sg_zero["detected"] == 1
    assert sg_zero["failed"] == 1
    assert sg_zero["repaired"] == 0
    assert sg_zero["syntaxRepairs"] == 0

    gw_one = _SpyGateway([denied_bad, denied_bad])
    res_one = _impl_agent(gw_one, repair_attempts=1).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=[".env.py"])
    )
    assert res_one.status == "FAILED"
    assert len(gw_one.requests) == 2
    assert gw_one.requests[1].metadata.get("repairAttempt") == 1
    assert gw_one.requests[1].metadata.get("syntaxRepair") is not True
    repair_msg = gw_one.requests[1].messages[-1].content
    assert ".env.py" in repair_msg
    assert "syntax" in repair_msg.lower()
    assert "deniedPaths" in res_one.errors[0].details
    sg_one = res_one.errors[0].details["syntaxGate"]
    assert sg_one["syntaxRepairs"] == 0


def test_sc004_at_most_one_syntax_repair_even_with_higher_repair_attempts() -> None:
    bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    gw = _SpyGateway([bad, bad, bad])
    res = _impl_agent(gw, repair_attempts=1).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=["src/a.py"])
    )
    assert res.status == "FAILED"
    assert len(gw.requests) == 2
    assert gw.requests[1].metadata.get("syntaxRepair") is True
    sg = res.errors[0].details["syntaxGate"]
    assert sg["detected"] == 1
    assert sg["repaired"] == 0
    assert sg["failed"] == 1
    assert sg["syntaxRepairs"] == 1


def test_fix_agent_sc004_at_most_one_syntax_repair_with_budget_three() -> None:
    setup_reply = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}]
    )
    base_req = make_implement_request(
        project_context=_project_ctx("off"), expected_files=["src/a.py"]
    )
    impl_res = _impl_agent(_SpyGateway([setup_reply])).execute(base_req)
    assert impl_res.status == "SUCCESS"
    code = impl_res.artifacts[0]
    review = Artifact(
        id="rev-fix-sc004",
        type="CODE_REVIEW",
        name="CODE_REVIEW.md",
        version="1",
        content={
            "format": "json",
            "text": "Changes requested",
            "review": {"findings": [], "verdict": "CHANGES_REQUESTED"},
        },
        created_by="agent-review",
        created_at=T_AWARE,
        metadata={"codeArtifactId": code.id, "codeVersion": code.version, "taskItemId": "T1"},
    )
    fix_req = make_implement_request(
        project_context=_project_ctx("enforce"), expected_files=["src/a.py"]
    ).model_copy(update={"agent_id": "agent-fix", "artifacts": [*base_req.artifacts, code, review]})
    bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    gw = _SpyGateway([bad, bad, bad, bad])
    res = _fix_agent(gw, repair_attempts=3).execute(fix_req)
    assert res.status == "FAILED"
    assert len(gw.requests) == 2
    assert gw.requests[1].metadata.get("syntaxRepair") is True


def test_syntax_repair_runs_with_repair_attempts_zero_and_spares_max_fixes() -> None:
    bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    good = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f():\n    return 1\n"}]
    )
    gw = _SpyGateway([bad, good])
    impl = _impl_agent(gw, repair_attempts=0)

    def _linked_meta(request: Any) -> dict[str, Any]:
        by_type = {a.type: a for a in request.artifacts}
        return {
            "taskItemId": "T1",
            "baseRef": "main",
            "specArtifactId": by_type["SPEC"].id,
            "specVersion": by_type["SPEC"].version,
            "planArtifactId": by_type["PLAN"].id,
            "planVersion": by_type["PLAN"].version,
            "taskArtifactId": by_type["TASK"].id,
            "taskVersion": by_type["TASK"].version,
            "codeArtifactId": by_type["CODE"].id,
            "codeVersion": by_type["CODE"].version,
        }

    def _review(request: Any) -> Any:
        from asf.contracts.models import AgentResult, RunMetrics

        return AgentResult(
            request_id=request.request_id,
            agent_id="agent-review",
            status="SUCCESS",
            output={"verdict": "APPROVE"},
            artifacts=[
                Artifact(
                    id="rev-1",
                    type="CODE_REVIEW",
                    name="CODE_REVIEW.md",
                    version="1",
                    content={"review": {"verdict": "APPROVE", "findings": []}},
                    created_by="agent-review",
                    created_at=T_AWARE,
                    metadata=_linked_meta(request),
                )
            ],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    def _test(request: Any) -> Any:
        from asf.contracts.models import AgentResult, RunMetrics

        return AgentResult(
            request_id=request.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "PASS"},
            artifacts=[
                Artifact(
                    id="test-1",
                    type="TEST_REPORT",
                    name="TEST_REPORT.md",
                    version="1",
                    content={"report": {"verdict": "PASS"}},
                    created_by="agent-test",
                    created_at=T_AWARE,
                    metadata=_linked_meta(request),
                )
            ],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    def _passthrough_artifact(art: Artifact, agent_id: str) -> Any:
        def _produce(request: Any) -> Any:
            from asf.contracts.models import AgentResult, RunMetrics

            return AgentResult(
                request_id=request.request_id,
                agent_id=agent_id,
                status="SUCCESS",
                output={"summary": "ok"},
                artifacts=[art],
                metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
            )

        return _produce

    base_req = make_implement_request(
        project_context=_project_ctx("enforce"), expected_files=["src/a.py"]
    )
    defn = WorkflowDefinition(
        id="wf-sg",
        name="Syntax Gate Workflow",
        version="1",
        steps=[
            WorkflowStepDef(
                id="spec",
                name="Spec",
                type="AGENT",
                stage="SPECIFYING",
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
                id="rev",
                name="Review",
                type="AGENT",
                stage="REVIEWING",
                agent_type="review",
                requires_approval=False,
                consumes=["SPEC", "PLAN", "TASK", "CODE"],
                produces=["CODE_REVIEW"],
            ),
            WorkflowStepDef(
                id="tst",
                name="Test",
                type="AGENT",
                stage="TESTING",
                agent_type="test",
                requires_approval=False,
                consumes=["SPEC", "PLAN", "TASK", "CODE"],
                produces=["TEST_REPORT"],
            ),
        ],
    )
    registry = AgentRegistry()
    registry.register(
        _StubWorkflowAgent("spec", _passthrough_artifact(base_req.artifacts[0], "agent-spec"))
    )
    registry.register(
        _StubWorkflowAgent("plan", _passthrough_artifact(base_req.artifacts[1], "agent-plan"))
    )
    registry.register(
        _StubWorkflowAgent("task", _passthrough_artifact(base_req.artifacts[2], "agent-task"))
    )
    registry.register(impl)
    registry.register(_StubWorkflowAgent("review", _review))
    registry.register(_StubWorkflowAgent("test", _test))
    store = InMemoryStore()
    orch = Orchestrator(
        definition=defn,
        registry=registry,
        store=store,
        clock=lambda: T_AWARE,
        new_id=counter_id("run-"),
        code_loop=CodeLoopPolicy(max_fixes=0),
    )
    run = orch.start(
        task_id="T1",
        project_id="p1",
        inputs={
            "impl": {"taskItemId": "T1", "ref": "main"},
            "rev": {"taskItemId": "T1", "ref": "main"},
            "tst": {"taskItemId": "T1", "ref": "main"},
        },
        context={"project": _project_ctx("enforce")},
    )
    final = orch.tick(run.id)
    while final.state.stage not in ("COMPLETED", "FAILED"):
        final = orch.tick(final.id)
    run_info = _describe_run(store, final.id)
    persisted = store.get_execution(final.id)
    assert len(gw.requests) >= 1, run_info
    impl_result = next(
        (r for r in persisted.results if r.agent_id == "agent-implement"),
        None,
    )
    assert impl_result is not None, run_info
    assert len(gw.requests) == 2 and gw.requests[1].metadata.get("syntaxRepair") is True, run_info
    assert final.state.stage == "COMPLETED", run_info
    assert final.state.revisions.get("__code_fix", 0) == 0, run_info
    assert impl_result.output["syntaxGate"]["repaired"] == 1, run_info
    assert impl_result.output["repairs"] == 0, run_info


@pytest.mark.parametrize("edit_format", ["blocks", "json"], ids=["blocks", "json"])
def test_repair_matches_original_base_and_prompt_read_only(edit_format: str) -> None:
    repo = InMemoryRepository({"main": {"src/a.py": "def f(x):\n    return x\n"}})
    req = make_implement_request(
        project_context=_project_ctx("enforce"),
        expected_files=["src/a.py", "src/helper.py"],
    )
    if edit_format == "blocks":
        bad_reply = (
            "FILE: src/a.py\n"
            "<<<<<<< SEARCH\n"
            "def f(x):\n"
            "    return x\n"
            "=======\n"
            "def f(x)\n"
            "    return x + 1\n"
            ">>>>>>> REPLACE"
        )
        good_reply = (
            "FILE: src/a.py\n"
            "<<<<<<< SEARCH\n"
            "def f(x):\n"
            "    return x\n"
            "=======\n"
            "def f(x):\n"
            "    return x + 1\n"
            ">>>>>>> REPLACE\n"
            "CREATE: src/helper.py\n"
            "<<<<<<< FILE\n"
            "HELPER = 1\n"
            ">>>>>>> FILE"
        )
    else:
        bad_reply = make_valid_changeset_reply(
            changes=[{"path": "src/a.py", "operation": "modify", "content": "def f(x)\n"}]
        )
        good_reply = make_valid_changeset_reply(
            changes=[
                {
                    "path": "src/a.py",
                    "operation": "modify",
                    "content": "def f(x):\n    return x + 2\n",
                },
                {"path": "src/helper.py", "operation": "create", "content": "HELPER = 1\n"},
            ]
        )
    gw = _SpyGateway([bad_reply, good_reply])
    res = _impl_agent(gw, repo=repo, edit_format=edit_format, repair_attempts=0).execute(req)
    assert res.status == "SUCCESS"
    assert len(gw.requests) == 2
    assert res.output["syntaxGate"]["repaired"] == 1
    repair_prompt = gw.requests[1].messages[-1].content
    assert "read-only" in repair_prompt.lower()
    assert "original" in repair_prompt.lower()
    assert "001 | def f(x)" in repair_prompt
    changes = res.artifacts[0].content["changeSet"]["changes"]
    assert {c["path"] for c in changes} == {"src/a.py", "src/helper.py"}


def test_merges_syntax_and_other_repairable_issues_into_one_call() -> None:
    mixed_bad = make_valid_changeset_reply(
        changes=[
            {"path": "src/a.py", "operation": "create", "content": "def f()\n"},
            {"path": "src/not_expected.py", "operation": "create", "content": "x = 1\n"},
        ]
    )
    good = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f():\n    return 1\n"}]
    )
    gw = _SpyGateway([mixed_bad, good])
    req = make_implement_request(
        project_context=_project_ctx("enforce"), expected_files=["src/a.py"]
    )
    res = _impl_agent(gw, repair_attempts=0).execute(req)
    assert res.status == "SUCCESS"
    assert len(gw.requests) == 2
    repair_prompt = gw.requests[1].messages[-1].content
    assert "src/not_expected.py" in repair_prompt
    assert "001 | def f()" in repair_prompt


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"], ids=["off", "observe", "enforce"])
def test_agent_modes_off_observe_enforce_without_secrets(
    mode: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    good = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f():\n    return 1\n"}]
    )
    caplog.set_level(logging.INFO)
    replies = [bad, good] if mode == "enforce" else [bad]
    gw = _SpyGateway(replies)
    res = _impl_agent(gw, repair_attempts=0).execute(
        make_implement_request(project_context=_project_ctx(mode), expected_files=["src/a.py"])
    )
    assert res.status == "SUCCESS"
    if mode == "off":
        assert len(gw.requests) == 1
        assert "syntaxGate" not in res.output
        assert "Syntax gate (observe):" not in caplog.text
        return
    if mode == "observe":
        assert len(gw.requests) == 1
        sg = res.output["syntaxGate"]
        assert sg["mode"] == "observe"
        assert sg["observedDetected"] == 1
        assert sg["detected"] == 0
        assert sg["detected"] == sg["repaired"] + sg["failed"]
        gate_records = [r for r in caplog.records if hasattr(r, "syntax_gate")]
        assert len(gate_records) >= 1
        assert gate_records[-1].syntax_gate["observedDetected"] == 1
        assert "Syntax gate (observe):" in caplog.text
        return
    assert len(gw.requests) == 2
    sg = res.output["syntaxGate"]
    assert sg["mode"] == "enforce"
    assert sg["detected"] == 1
    assert sg["repaired"] == 1
    assert sg["failed"] == 0


def test_syntax_gate_redacts_secrets_across_all_channels(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad_with_secret = make_valid_changeset_reply(
        changes=[
            {
                "path": "src/a.py",
                "operation": "create",
                "content": f"# {_FAKE_SECRET}\ndef f()\n",
            }
        ]
    )
    caplog.set_level(logging.INFO)

    res_obs = _impl_agent(_SpyGateway([bad_with_secret])).execute(
        make_implement_request(project_context=_project_ctx("observe"), expected_files=["src/a.py"])
    )
    assert res_obs.status == "FAILED"
    assert "Syntax gate (observe):" not in caplog.text
    assert "secretIssues" in res_obs.errors[0].details
    assert _FAKE_SECRET not in str(res_obs.errors[0].details)
    assert _FAKE_SECRET not in caplog.text

    caplog.clear()
    gw_enf = _SpyGateway([bad_with_secret])
    res_enf = _impl_agent(gw_enf, repair_attempts=0).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=["src/a.py"])
    )
    assert res_enf.status == "FAILED"
    assert len(gw_enf.requests) == 1
    assert "secretIssues" in res_enf.errors[0].details
    assert _FAKE_SECRET not in str(res_enf.errors[0].details)
    assert _FAKE_SECRET not in caplog.text


def test_persists_syntax_gate_in_error_details_across_runs() -> None:
    bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    gw = _SpyGateway([bad, bad])
    impl = _impl_agent(gw, repair_attempts=0)
    base_req = make_implement_request(
        project_context=_project_ctx("enforce"), expected_files=["src/a.py"]
    )

    def _artifact_step(art: Artifact, agent_id: str) -> Any:
        def _produce(request: Any) -> Any:
            from asf.contracts.models import AgentResult, RunMetrics

            return AgentResult(
                request_id=request.request_id,
                agent_id=agent_id,
                status="SUCCESS",
                output={"summary": "ok"},
                artifacts=[art],
                metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
            )

        return _produce

    defn = WorkflowDefinition(
        id="wf-sg-fail",
        name="Syntax Gate Fail Workflow",
        version="1",
        steps=[
            WorkflowStepDef(
                id="spec",
                name="Spec",
                type="AGENT",
                stage="SPECIFYING",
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
                produces=["PLAN"],
            ),
            WorkflowStepDef(
                id="task",
                name="Task",
                type="AGENT",
                stage="TASK_PLANNING",
                agent_type="task",
                requires_approval=False,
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
        ],
    )
    registry = AgentRegistry()
    registry.register(
        _StubWorkflowAgent("spec", _artifact_step(base_req.artifacts[0], "agent-spec"))
    )
    registry.register(
        _StubWorkflowAgent("plan", _artifact_step(base_req.artifacts[1], "agent-plan"))
    )
    registry.register(
        _StubWorkflowAgent("task", _artifact_step(base_req.artifacts[2], "agent-task"))
    )
    registry.register(impl)
    store = InMemoryStore()
    orch = Orchestrator(
        definition=defn,
        registry=registry,
        store=store,
        clock=lambda: T_AWARE,
        new_id=counter_id("run-"),
    )
    run = orch.start(
        task_id="T1",
        project_id="p1",
        inputs={"impl": {"taskItemId": "T1", "ref": "main"}},
        context={"project": _project_ctx("enforce")},
    )
    final = orch.tick(run.id)
    while final.state.stage not in ("COMPLETED", "FAILED"):
        final = orch.tick(final.id)
    run_info = _describe_run(store, final.id)
    assert final.state.stage == "FAILED", run_info
    persisted = store.get_execution(final.id)
    impl_result = next(
        (r for r in persisted.results if r.agent_id == "agent-implement"),
        None,
    )
    assert impl_result is not None, run_info
    assert len(gw.requests) >= 1, run_info
    sg = impl_result.errors[0].details["syntaxGate"]
    assert sg["detected"] == 1, run_info
    assert sg["repaired"] == 0, run_info
    assert sg["failed"] == 1, run_info


def test_repair_returning_clean_syntax_with_secret_fails_d1_without_extra_retry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    clean_secret = make_valid_changeset_reply(
        changes=[
            {"path": "src/a.py", "operation": "create", "content": f"KEY = '{_FAKE_SECRET}'\n"}
        ]
    )
    caplog.set_level(logging.INFO)
    gw = _SpyGateway([bad, clean_secret])
    res = _impl_agent(gw, repair_attempts=1).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=["src/a.py"])
    )
    assert res.status == "FAILED"
    assert len(gw.requests) == 2
    details = res.errors[0].details
    assert "secretIssues" in details
    assert _FAKE_SECRET not in str(details)
    assert _FAKE_SECRET not in caplog.text
    if "syntaxGate" in details:
        sg = details["syntaxGate"]
        assert sg["detected"] == 1
        assert sg["repaired"] == 0
        assert sg["failed"] == 1


def test_implement_out_of_scope_then_legacy_repair_triggers_syntax_repair_once() -> None:
    out_of_scope = make_valid_changeset_reply(
        changes=[{"path": "src/wrong.py", "operation": "create", "content": "x = 1\n"}]
    )
    syntax_bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    clean = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f():\n    return 1\n"}]
    )
    gw = _SpyGateway([out_of_scope, syntax_bad, clean])
    res = _impl_agent(gw, repair_attempts=1).execute(
        make_implement_request(project_context=_project_ctx("enforce"), expected_files=["src/a.py"])
    )
    assert res.status == "SUCCESS"
    assert len(gw.requests) == 3
    assert "repairAttempt" not in gw.requests[0].metadata
    assert gw.requests[0].metadata.get("syntaxRepair") is not True
    assert gw.requests[1].metadata.get("repairAttempt") == 1
    assert gw.requests[1].metadata.get("syntaxRepair") is not True
    assert gw.requests[2].metadata.get("syntaxRepair") is True
    assert "repairAttempt" not in gw.requests[2].metadata
    assert res.output["repairs"] == 1
    sg = res.output["syntaxGate"]
    assert sg["detected"] == 1
    assert sg["repaired"] == 1
    assert sg["failed"] == 0
    assert sg["syntaxRepairs"] == 1


@pytest.mark.parametrize(
    "failure_action",
    [RuntimeError("boom fix mid-repair"), asyncio.CancelledError()],
    ids=["runtime-error", "cancelled"],
)
def test_fix_agent_telemetry_invariant_on_runtime_error_and_cancel(
    failure_action: BaseException,
    caplog: pytest.LogCaptureFixture,
) -> None:
    setup_reply = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}]
    )
    base_req = make_implement_request(
        project_context=_project_ctx("off"), expected_files=["src/a.py"]
    )
    impl_res = _impl_agent(_SpyGateway([setup_reply])).execute(base_req)
    assert impl_res.status == "SUCCESS"
    code = impl_res.artifacts[0]
    review = Artifact(
        id="rev-fix-err",
        type="CODE_REVIEW",
        name="CODE_REVIEW.md",
        version="1",
        content={
            "format": "json",
            "text": "Changes requested",
            "review": {"findings": [], "verdict": "CHANGES_REQUESTED"},
        },
        created_by="agent-review",
        created_at=T_AWARE,
        metadata={"codeArtifactId": code.id, "codeVersion": code.version, "taskItemId": "T1"},
    )
    fix_req = make_implement_request(
        project_context=_project_ctx("enforce"), expected_files=["src/a.py"]
    ).model_copy(update={"agent_id": "agent-fix", "artifacts": [*base_req.artifacts, code, review]})
    bad = make_valid_changeset_reply(
        changes=[{"path": "src/a.py", "operation": "create", "content": "def f()\n"}]
    )
    gw = _SpyGateway([bad, failure_action])
    caplog.set_level(logging.INFO)
    if isinstance(failure_action, asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            _fix_agent(gw, repair_attempts=0).execute(fix_req)
        gate_records = [r for r in caplog.records if hasattr(r, "syntax_gate")]
        assert len(gate_records) >= 1
        sg_rec = gate_records[-1].syntax_gate
        assert sg_rec["detected"] == 1
        assert sg_rec["repaired"] == 0
        assert sg_rec["failed"] == 1
        assert sg_rec["detected"] == sg_rec["repaired"] + sg_rec["failed"]
        return

    res = _fix_agent(gw, repair_attempts=0).execute(fix_req)
    assert res.status == "FAILED"
    assert len(gw.requests) == 2
    sg = res.errors[0].details.get("syntaxGate")
    assert sg is not None
    assert sg["detected"] == 1
    assert sg["repaired"] == 0
    assert sg["failed"] == 1
    _assert_invariant(sg)
