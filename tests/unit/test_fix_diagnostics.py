from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.service.review_state import escalation_waiting
from asf.common.constants.errors import BlockedReason
from asf.contracts.models import (
    AgentMetadata,
    AgentRequest,
    AgentResult,
    Artifact,
    RunMetrics,
    ValidationResult,
)
from asf.orchestrator import AgentRegistry, CodeLoopPolicy, Orchestrator
from asf.orchestrator.code_loop import ESCALATED_STAGE, FIX_STEP, TEST_ESCALATED_STAGE
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.integration.test_chain import make_task_artifact
from tests.unit.test_orchestrator import NOW


def _code_loop_definition() -> WorkflowDefinition:
    return WorkflowDefinition(
        id="code",
        name="Code",
        version="1",
        steps=[
            WorkflowStepDef(
                id="spec",
                name="Spec",
                type="AGENT",
                stage="SPEC_READY",
                agent_type="spec",
                requires_approval=False,
                produces=["SPEC"],
            ),
            WorkflowStepDef(
                id="plan",
                name="Plan",
                type="AGENT",
                stage="PLAN_READY",
                agent_type="plan",
                requires_approval=False,
                consumes=["SPEC"],
                produces=["PLAN"],
            ),
            WorkflowStepDef(
                id="task",
                name="Task",
                type="AGENT",
                stage="TASK_READY",
                agent_type="task",
                requires_approval=False,
                consumes=["SPEC", "PLAN"],
                produces=["TASK"],
            ),
            *[
                WorkflowStepDef(
                    id=kind,
                    name=kind,
                    type="AGENT",
                    stage=kind.upper(),
                    agent_type=kind,
                    requires_approval=False,
                    consumes=consumes,
                    produces=[artifact],
                )
                for kind, consumes, artifact in (
                    ("implement", ["SPEC", "PLAN", "TASK"], "CODE"),
                    ("review", ["SPEC", "PLAN", "TASK", "CODE"], "CODE_REVIEW"),
                    ("test", ["SPEC", "PLAN", "TASK", "CODE"], "TEST_REPORT"),
                )
            ],
        ],
    )


def _linked_meta(req: AgentRequest, code: Artifact | None = None) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "taskItemId": "T1",
        "baseRef": "main",
        "baseCommitSha": "a" * 40,
        "baseSnapshotFingerprint": "s" * 64,
        "testCommands": [["pytest", "-q"]],
    }
    for kind in ("SPEC", "PLAN", "TASK"):
        upstream = next((a for a in req.artifacts if a.type == kind), None)
        if upstream is not None:
            meta[kind.lower() + "ArtifactId"] = upstream.id
            meta[kind.lower() + "Version"] = upstream.version
    if code is not None:
        meta["codeArtifactId"] = code.id
        meta["codeVersion"] = code.version
    return meta


def _code_artifact(
    req: AgentRequest,
    *,
    artifact_id: str,
    version: str,
    changes: list[dict[str, Any]],
    revision_of: str | None = None,
    created_by: str = "agent-implement",
) -> Artifact:
    meta = _linked_meta(req)
    if revision_of is not None:
        meta["revisionOf"] = revision_of
    return Artifact(
        id=artifact_id,
        type="CODE",
        name="Code",
        version=version,
        content={"format": "json", "changeSet": {"changes": changes}, "text": "code"},
        metadata=meta,
        created_by=created_by,
        created_at=NOW,
    )


def _test_artifact(
    req: AgentRequest,
    *,
    artifact_id: str,
    verdict: str,
    commands: list[dict[str, Any]],
) -> Artifact:
    code = next(a for a in req.artifacts if a.type == "CODE")
    return Artifact(
        id=artifact_id,
        type="TEST_REPORT",
        name="Test report",
        version="1",
        content={
            "format": "json",
            "report": {"verdict": verdict, "commands": commands},
            "text": verdict,
        },
        metadata=_linked_meta(req, code),
        created_by="agent-test",
        created_at=NOW,
    )


class _ScriptAgent:
    def __init__(self, agent_type: str, handler: Any) -> None:
        self._agent_type = agent_type
        self._handler = handler
        self.calls: int = 0

    def get_metadata(self) -> AgentMetadata:
        return AgentMetadata(
            id=f"agent-{self._agent_type}",
            name=self._agent_type,
            type=self._agent_type,
            version="1.0.0",
            status="IDLE",
        )

    def validate(self, request: AgentRequest) -> ValidationResult:
        del request
        return ValidationResult(valid=True)

    def execute(self, request: AgentRequest) -> AgentResult:
        self.calls += 1
        return self._handler(request, self.calls)


def _simple_artifact_agent(kind: str) -> _ScriptAgent:
    return _ScriptAgent(
        kind.lower(),
        lambda req, _n: AgentResult(
            request_id=req.request_id,
            agent_id=f"agent-{kind.lower()}",
            status="SUCCESS",
            output={},
            artifacts=[
                Artifact(
                    id=f"{kind.lower()}-1",
                    type=kind,
                    name=kind,
                    version="1",
                    content={"text": kind},
                    created_by=f"agent-{kind.lower()}",
                    created_at=NOW,
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
    )


def _task_step_result(req: AgentRequest, _n: int) -> AgentResult:
    return AgentResult(
        request_id=req.request_id,
        agent_id="agent-task",
        status="SUCCESS",
        output={"tasks": json.loads(make_task_artifact().content["text"])["tasks"]},
        artifacts=[make_task_artifact()],
        metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
    )


def _build_orchestrator(
    *,
    implement_fn: Any,
    review_fn: Any,
    test_fn: Any,
    fix_fn: Any,
) -> tuple[Orchestrator, dict[str, _ScriptAgent]]:
    reg = AgentRegistry()
    agents = {
        "spec": _simple_artifact_agent("SPEC"),
        "plan": _simple_artifact_agent("PLAN"),
        "task": _ScriptAgent("task", _task_step_result),
        "implement": _ScriptAgent("implement", implement_fn),
        "review": _ScriptAgent("review", review_fn),
        "test": _ScriptAgent("test", test_fn),
        "fix": _ScriptAgent("fix", fix_fn),
    }
    for agent in agents.values():
        reg.register(agent)
    counter = itertools.count(1)
    orch = Orchestrator(
        _code_loop_definition(),
        reg,
        clock=lambda: NOW,
        new_id=lambda: f"id-{next(counter)}",
        code_loop=CodeLoopPolicy(max_fixes=3, all_task_items=False),
    )
    return orch, agents


def _drive(orch: Orchestrator, run_id: str, max_ticks: int = 20) -> Any:
    run = orch.get(run_id)
    for _ in range(max_ticks):
        if run.state.stage in ("COMPLETED", "FAILED", "CANCELLED", "BLOCKED", ESCALATED_STAGE):
            return run
        run = orch.tick(run_id)
    return run


def _start_run(orch: Orchestrator) -> Any:
    return orch.start(
        task_id="t1",
        project_id="p1",
        inputs=_start_inputs(),
        context={"project": {"testCommands": [["pytest", "-q"]]}},
    )


def _start_inputs() -> dict[str, Any]:
    return {
        "task": {"requirement": "demo"},
        "implement": {"taskItemId": "T1", "ref": "main"},
        "review": {"taskItemId": "T1", "ref": "main"},
        "test": {"taskItemId": "T1", "ref": "main"},
    }


def _approve_review(req: AgentRequest, n: int) -> AgentResult:
    code = next(a for a in req.artifacts if a.type == "CODE")
    art = Artifact(
        id=f"rev-{n}",
        type="CODE_REVIEW",
        name="Review",
        version="1",
        content={"format": "json", "review": {"verdict": "APPROVE"}, "text": "ok"},
        metadata=_linked_meta(req, code),
        created_by="agent-review",
        created_at=NOW,
    )
    return AgentResult(
        request_id=req.request_id,
        agent_id="agent-review",
        status="SUCCESS",
        output={"verdict": "APPROVE"},
        artifacts=[art],
        metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
    )


def test_identical_fix_changeset_escalates_early_with_fix_no_progress() -> None:
    v1_changes = [{"path": "src/app.py", "operation": "create", "content": "x = 1\n"}]
    v2_changes = [{"path": "src/app.py", "operation": "create", "content": "x = 2\n"}]
    orch, agents = _build_orchestrator(
        implement_fn=lambda req, _n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-implement",
            status="SUCCESS",
            output={},
            artifacts=[_code_artifact(req, artifact_id="code-1", version="1", changes=v1_changes)],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        review_fn=_approve_review,
        test_fn=lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "FAIL"},
            artifacts=[
                _test_artifact(
                    req,
                    artifact_id=f"rep-{n}",
                    verdict="FAIL",
                    commands=[
                        {
                            "argv": ["pytest", "-q"],
                            "exitCode": 1,
                            "stdout": "",
                            "stderr": f"AssertionError: bad attempt {n}",
                        }
                    ],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        fix_fn=lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-fix",
            status="SUCCESS",
            output={},
            artifacts=[
                _code_artifact(
                    req,
                    artifact_id=f"code-{n + 1}",
                    version=str(n + 1),
                    changes=v2_changes,
                    revision_of=f"code-{n}",
                    created_by="agent-fix",
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
    )
    run = _start_run(orch)
    final = _drive(orch, run.id)
    assert final.state.stage == ESCALATED_STAGE, final.errors
    assert final.state.revisions.get(FIX_STEP) == 2
    assert agents["fix"].calls == 2
    assert agents["test"].calls == 2
    esc_events = [
        o.event
        for o in final.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc_events and esc_events[-1].metadata.get("reason") == "FIX_NO_PROGRESS"


def test_unchanged_test_failure_signature_warns_only_and_respects_max_fixes() -> None:
    secret_a = "Bearer " + "secret_token_alpha_123456"
    secret_b = "Bearer " + "secret_token_beta_987654"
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
        test_fn=lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "FAIL"},
            artifacts=[
                _test_artifact(
                    req,
                    artifact_id=f"rep-{n}",
                    verdict="FAIL",
                    commands=[
                        {
                            "argv": ["pytest", "-q"],
                            "exitCode": 1,
                            "stdout": "",
                            "stderr": (
                                f"FAILED tests/test_app.py::test_val - AssertionError\n"
                                f"{secret_a if n == 1 else secret_b}"
                            ),
                        }
                    ],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        fix_fn=lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-fix",
            status="SUCCESS",
            output={},
            artifacts=[
                _code_artifact(
                    req,
                    artifact_id=f"code-{n + 1}",
                    version=str(n + 1),
                    changes=[
                        {"path": "src/app.py", "operation": "create", "content": f"x = {n + 2}\n"}
                    ],
                    revision_of=f"code-{n}",
                    created_by="agent-fix",
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
    )
    run = _start_run(orch)
    final = _drive(orch, run.id, max_ticks=30)
    assert final.state.stage == TEST_ESCALATED_STAGE, final.errors
    assert final.state.revisions.get(FIX_STEP) == 2
    assert agents["fix"].calls == 2
    assert agents["test"].calls == 3
    esc = [
        o.event
        for o in final.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc and esc[-1].metadata.get("reason") == "FIX_NO_PROGRESS"
    assert "stalled" in esc[-1].message.lower()
    waiting = escalation_waiting(final, None, {}, {"used": 2, "max": 3})
    diag = waiting["fixDiagnostics"]
    assert diag["testFailures"][0]["command"] == "pytest -q"
    assert diag["testFailures"][0]["exitCode"] == 1
    assert "secret_token_beta_987654" not in diag["testFailures"][0]["outputTail"]
    assert diag["codeDiffs"][0]["fromVersion"] == "1"
    assert diag["codeDiffs"][0]["toVersion"] == "2"
    assert "+x = 3" in diag["codeDiffs"][0]["diff"]
    assert diag["suggestedActions"]


@pytest.mark.parametrize(
    ("changed_path", "stderr"),
    [
        ("src/app.py", "KeyError: 'ASF_GITLAB_TOKEN' Bearer secret_val_999_token_123456"),
        (
            "apps/dashboard/src/App.tsx",
            "FAILED tests/unit/test_api_demo.py::test_workflow_view - AssertionError",
        ),
        ("src/app.py", "wrong tree: imported from C:/venv/Lib/site-packages/asf"),
    ],
)
def test_env_or_baseline_test_failure_blocks_without_entering_fix_loop(
    changed_path: str, stderr: str
) -> None:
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
                    changes=[{"path": changed_path, "operation": "create", "content": "x = 1\n"}],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        review_fn=_approve_review,
        test_fn=lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "FAIL"},
            artifacts=[
                _test_artifact(
                    req,
                    artifact_id=f"rep-{n}",
                    verdict="FAIL",
                    commands=[
                        {"argv": ["pytest", "-q"], "exitCode": 1, "stdout": "", "stderr": stderr}
                    ],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        fix_fn=lambda req, n: pytest.fail("FixAgent must not be called on ENV_FAILURE"),
    )
    run = _start_run(orch)
    final = _drive(orch, run.id)
    assert final.state.stage == TEST_ESCALATED_STAGE
    esc = [
        o.event
        for o in final.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc and esc[-1].metadata.get("reason") == BlockedReason.ENV_FAILURE.value
    assert "secret_val_999_token_123456" not in esc[-1].message
    assert agents["fix"].calls == 0
    assert final.state.revisions.get(FIX_STEP, 0) == 0

    from asf.orchestrator.test_ops import SkipRequest, skip_tests

    with pytest.raises(ValueError, match="Only a verified NO_TESTS stop can be skipped"):
        skip_tests(orch, SkipRequest(run_id=final.id, reason="attempt bypass"))
    assert orch.get(final.id).state.stage == TEST_ESCALATED_STAGE


def test_real_pytest_code_import_typo_vs_missing_env_dependency(tmp_path: Path) -> None:
    import sys

    from asf.orchestrator.fix_diagnostics import classify_test_env_failure
    from asf.tools.changeset import ChangeSet, FileChange
    from asf.tools.local import LocalSandbox
    from asf.tools.ports import CommandSpec

    # 1) Code introduces a wrong import in changed file -> real pytest exit 2 -> NOT ENV_FAILURE
    repo_code = tmp_path / "code_typo"
    repo_code.mkdir()
    (repo_code / "calculator.py").write_text("import nonexistent_typo_mod\n", encoding="utf-8")
    (repo_code / "test_calc.py").write_text("import calculator\n\ndef test_ok(): pass\n")
    sandbox1 = LocalSandbox(repo_code)
    res1 = sandbox1.run(
        (CommandSpec(argv=(sys.executable, "-m", "pytest", "-q")),),
        ChangeSet(
            changes=[
                FileChange(
                    path="calculator.py",
                    operation="modify",
                    content="import nonexistent_typo_mod\n",
                )
            ]
        ),
        "HEAD",
    )
    cmd1 = res1.commands[0]
    assert cmd1.exit_code == 2
    rep1 = Artifact(
        id="rep-typo",
        type="TEST_REPORT",
        name="TEST_REPORT",
        version="1",
        content={
            "format": "json",
            "report": {
                "verdict": "FAIL",
                "commands": [
                    {
                        "argv": ["pytest", "-q"],
                        "exitCode": cmd1.exit_code,
                        "stdout": cmd1.stdout,
                        "stderr": cmd1.stderr,
                    }
                ],
            },
        },
        created_by="agent-test",
        created_at=NOW,
    )
    code1 = Artifact(
        id="c-typo",
        type="CODE",
        name="CODE",
        version="1",
        content={"changeSet": {"changes": [{"path": "calculator.py", "operation": "modify"}]}},
        created_by="agent-implement",
        created_at=NOW,
    )
    assert classify_test_env_failure(rep1, code1)[0] is False

    # 2) Unchanged baseline/test imports missing env dependency -> real pytest exit 2 -> ENV_FAILURE
    repo_env = tmp_path / "env_dep"
    repo_env.mkdir()
    (repo_env / "helper.py").write_text("x = 1\n", encoding="utf-8")
    (repo_env / "test_env.py").write_text(
        "import nonexistent_env_dep_pkg\n\ndef test_ok(): pass\n",
        encoding="utf-8",
    )
    sandbox2 = LocalSandbox(repo_env)
    res2 = sandbox2.run(
        (CommandSpec(argv=(sys.executable, "-m", "pytest", "-q")),),
        ChangeSet(changes=[FileChange(path="helper.py", operation="modify", content="x = 2\n")]),
        "HEAD",
    )
    cmd2 = res2.commands[0]
    assert cmd2.exit_code == 2
    rep2 = Artifact(
        id="rep-env",
        type="TEST_REPORT",
        name="TEST_REPORT",
        version="1",
        content={
            "format": "json",
            "report": {
                "verdict": "FAIL",
                "commands": [
                    {
                        "argv": ["pytest", "-q"],
                        "exitCode": cmd2.exit_code,
                        "stdout": cmd2.stdout,
                        "stderr": cmd2.stderr,
                    }
                ],
            },
        },
        created_by="agent-test",
        created_at=NOW,
    )
    code2 = Artifact(
        id="c-env",
        type="CODE",
        name="CODE",
        version="1",
        content={"changeSet": {"changes": [{"path": "helper.py", "operation": "modify"}]}},
        created_by="agent-implement",
        created_at=NOW,
    )
    assert classify_test_env_failure(rep2, code2)[0] is True


@pytest.mark.parametrize(
    "changes",
    [
        [],
        [{"path": "a.py", "operation": "create"}],
        [{"path": "a.py", "operation": "modify", "content": None}],
        [{"path": "", "operation": "create", "content": "x"}],
        [{"path": "a.py", "operation": "unknown", "content": "x"}],
        ["not-a-dict"],
    ],
)
def test_malformed_changeset_returns_none_and_never_matches(changes: list[Any]) -> None:
    from asf.orchestrator.fix_diagnostics import changeset_fingerprint, is_identical_fix

    art_a = Artifact(
        id="c1",
        type="CODE",
        name="Code",
        version="1",
        content={"format": "json", "changeSet": {"changes": changes}, "text": "c"},
        created_by="agent-fix",
        created_at=NOW,
    )
    art_b = art_a.model_copy(update={"id": "c2"})
    assert changeset_fingerprint(art_a) is None
    assert is_identical_fix(art_a, art_b) is False


def test_has_repeated_changeset_scoped_by_item_baseref_and_resume_restart() -> None:
    from asf.orchestrator.fix_diagnostics import has_repeated_changeset
    from asf.state_machine import RunState
    from asf.storage.memory import InMemoryStore

    store = InMemoryStore()
    orch_base, _ = _build_orchestrator(
        implement_fn=lambda r, n: None,
        review_fn=_approve_review,
        test_fn=lambda r, n: None,
        fix_fn=lambda r, n: None,
    )
    orch = Orchestrator(
        _code_loop_definition(),
        orch_base._registry,
        clock=lambda: NOW,
        new_id=orch_base._new_id,
        store=store,
        code_loop=CodeLoopPolicy(max_fixes=3, all_task_items=False),
    )
    run = _start_run(orch)
    changes = [{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}]
    c_t1_main = Artifact(
        id="c1",
        type="CODE",
        name="Code",
        version="1",
        content={"changeSet": {"changes": changes}},
        metadata={
            "taskItemId": "T1",
            "baseRef": "main",
            "baseCommitSha": "1" * 40,
            "baseSnapshotFingerprint": "s" * 64,
            "testCommands": [["pytest", "-q"]],
        },
        created_by="agent-fix",
        created_at=NOW,
    )
    c_t2_main = c_t1_main.model_copy(
        update={
            "id": "c2",
            "metadata": {**c_t1_main.metadata, "taskItemId": "T2"},
        }
    )
    c_t1_dev = c_t1_main.model_copy(
        update={
            "id": "c3",
            "metadata": {**c_t1_main.metadata, "baseRef": "develop"},
        }
    )
    c_t1_moved_sha = c_t1_main.model_copy(
        update={
            "id": "c3b",
            "metadata": {**c_t1_main.metadata, "baseCommitSha": "2" * 40},
        }
    )
    c_t1_new_cmds = c_t1_main.model_copy(
        update={
            "id": "c3c",
            "metadata": {**c_t1_main.metadata, "testCommands": [["pytest", "-k", "unit"]]},
        }
    )
    with orch._edit(run.id) as live:
        live.task_order = ["T1", "T2"]
        live.item_index = 0
        live.artifact_history["c1"] = c_t1_main
        assert has_repeated_changeset(live, c_t2_main) is False
        assert has_repeated_changeset(live, c_t1_dev) is False
        assert has_repeated_changeset(live, c_t1_moved_sha) is False
        assert has_repeated_changeset(live, c_t1_new_cmds) is False
        for missing_key in (
            "taskItemId",
            "baseRef",
            "baseCommitSha",
            "baseSnapshotFingerprint",
            "testCommands",
        ):
            incomplete_meta = {k: v for k, v in c_t1_main.metadata.items() if k != missing_key}
            c_missing = c_t1_main.model_copy(update={"id": "cm", "metadata": incomplete_meta})
            assert has_repeated_changeset(live, c_missing) is False
        live.state = RunState(stage=ESCALATED_STAGE, revisions={FIX_STEP: 3})

    # Restart orchestrator and resume: pre-resume c1 must NOT block first post-resume fix
    restarted = Orchestrator(
        _code_loop_definition(),
        orch_base._registry,
        clock=lambda: NOW,
        new_id=orch_base._new_id,
        store=store,
        code_loop=CodeLoopPolicy(max_fixes=5, all_task_items=False),
    )
    resumed = restarted.resume(run.id, reason="retry with guidance")
    c_post_1 = c_t1_main.model_copy(update={"id": "c4", "version": "2"})
    assert has_repeated_changeset(resumed, c_post_1) is False
    with restarted._edit(run.id) as live:
        live.artifact_history["c4"] = c_post_1
        # Simulate SQL/JSON dict key reordering on restart
        reordered = dict(reversed(list(live.artifact_history.items())))
        live.artifact_history = reordered
        c_post_2 = c_t1_main.model_copy(update={"id": "c5", "version": "3"})
        assert has_repeated_changeset(live, c_post_2) is True

    # resume_failed also records beforeArtifactIds so pre-resume c1 does not block
    with restarted._edit(run.id) as live:
        live.state = RunState(stage="FAILED")
    resumed_failed = restarted.resume_failed(run.id)
    assert has_repeated_changeset(resumed_failed, c_post_1.model_copy(update={"id": "c6"})) is False


def test_failure_signature_returns_none_for_non_pytest_truncated_or_unknown() -> None:
    from asf.orchestrator.fix_diagnostics import failure_signature

    def _rep(argv: list[str], stderr: str) -> Artifact:
        return Artifact(
            id="r1",
            type="TEST_REPORT",
            name="Test report",
            version="1",
            content={
                "report": {
                    "verdict": "FAIL",
                    "commands": [{"argv": argv, "exitCode": 1, "stdout": "", "stderr": stderr}],
                }
            },
            created_by="agent-test",
            created_at=NOW,
        )

    assert failure_signature(_rep(["npm", "test"], "FAILED tests/a.py::test_1")) is None
    assert (
        failure_signature(
            _rep(["pytest", "-q"], "FAILED tests/a.py::test_1\n[truncated: 500 chars]")
        )
        is None
    )
    assert failure_signature(_rep(["pytest", "-q"], "generic unrecognized error")) is None


def test_static_violation_signature_and_unchanged_static_failure() -> None:
    import asf.orchestrator.fix_diagnostics as fd
    from asf.orchestrator.static_gate import StaticViolation

    sig_fn = getattr(fd, "static_violation_signature", None)
    unchanged_fn = getattr(fd, "is_unchanged_static_failure", None)
    assert sig_fn is not None, "static_violation_signature is not implemented"
    assert unchanged_fn is not None, "is_unchanged_static_failure is not implemented"
    v1 = StaticViolation("ruff", "src/a.py", 1, 1, "F401", "`os` unused")
    v2 = StaticViolation("ruff", "src/a.py", 2, 1, "F401", "`os` unused")
    v3 = StaticViolation("ruff", "src/b.py", 1, 1, "E501", "line too long")
    assert sig_fn((v1,)) == sig_fn((v2,))
    assert sig_fn((v1,)) != sig_fn((v3,))
    assert unchanged_fn((v1,), (v2,)) is True
    assert unchanged_fn((v1,), (v3,)) is False
