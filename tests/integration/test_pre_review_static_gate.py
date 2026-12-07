from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from asf.contracts.models import (
    AgentMetadata,
    AgentRequest,
    AgentResult,
    Artifact,
    RunMetrics,
    ValidationResult,
)
from asf.orchestrator import AgentRegistry, CodeLoopPolicy, Orchestrator
from asf.storage.memory import InMemoryStore
from asf.tools.changeset import ChangeSet
from asf.tools.ports import CommandResult, CommandSpec, SandboxResult
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef
from tests.unit.test_prompt_goldens import CAPTURES, GOLDEN_DIR, serialize

_NOW = datetime(2026, 2, 1, tzinfo=UTC)


class _SpySandbox:
    def __init__(
        self,
        responder: Callable[[Sequence[CommandSpec], ChangeSet, str], SandboxResult],
    ) -> None:
        self._responder = responder
        self.calls: list[tuple[tuple[CommandSpec, ...], ChangeSet, str]] = []

    def run(
        self,
        commands: Sequence[CommandSpec],
        changes: ChangeSet,
        ref: str,
        *,
        fail_fast: bool = True,
    ) -> SandboxResult:
        del fail_fast
        self.calls.append((tuple(commands), changes, ref))
        return self._responder(commands, changes, ref)


class _StubAgent:
    def __init__(self, agent_type: str, handler: Callable[[AgentRequest], AgentResult]) -> None:
        self._meta = AgentMetadata(
            id=f"agent-{agent_type}",
            name=agent_type,
            version="1",
            type=agent_type,
            status="IDLE",
            capabilities=[],
        )
        self._handler = handler

    def get_metadata(self) -> AgentMetadata:
        return self._meta

    def validate(self, request: AgentRequest) -> ValidationResult:
        del request
        return ValidationResult(valid=True, issues=[])

    def execute(self, request: AgentRequest) -> AgentResult:
        return self._handler(request)


def _workflow_def() -> WorkflowDefinition:
    return WorkflowDefinition(
        id="wf-static-gate",
        name="Static Gate Workflow",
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


def _configure_static_gate(orch: Orchestrator, sandbox: Any) -> None:
    fn = getattr(orch, "configure_static_gate", None)
    assert fn is not None, "Orchestrator.configure_static_gate is not implemented"
    fn(sandbox)


def _code_artifact(
    artifact_id: str,
    changes: list[dict[str, Any]],
    *,
    base_ref: str = "main",
    extra_meta: dict[str, Any] | None = None,
) -> Artifact:
    meta: dict[str, Any] = {
        "taskItemId": "T1",
        "baseRef": base_ref,
        "specArtifactId": "spec-1",
        "specVersion": "1",
        "planArtifactId": "plan-1",
        "planVersion": "1",
        "taskArtifactId": "task-1",
        "taskVersion": "1",
    }
    if extra_meta:
        meta.update(extra_meta)
    return Artifact(
        id=artifact_id,
        type="CODE",
        name="CODE.json",
        version="1",
        content={"changeset": {"changes": changes}},
        created_by="agent-implement",
        created_at=_NOW,
        metadata=meta,
    )


def _run_to_end(
    *,
    project_cfg: dict[str, Any],
    changes: list[dict[str, Any]],
    sandbox: _SpySandbox | None,
    base_ref: str = "main",
    impl_result_override: Callable[[AgentRequest], AgentResult] | None = None,
    extra_code_meta: dict[str, Any] | None = None,
    fix_handler_override: Callable[[AgentRequest], AgentResult] | None = None,
    review_verdicts: list[str] | None = None,
    max_fixes: int = 2,
    return_orch: bool = False,
) -> tuple[Any, list[AgentRequest], Any]:
    ids = count(1)
    review_requests: list[AgentRequest] = []
    verdict_iter = iter(review_verdicts or [])

    def spec_handler(req: AgentRequest) -> AgentResult:
        art = Artifact(
            id="spec-1",
            type="SPEC",
            name="SPEC.md",
            version="1",
            content={"format": "markdown", "text": "# Spec\n"},
            created_by="agent-spec",
            created_at=_NOW,
        )
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-spec",
            status="SUCCESS",
            output={"summary": "spec"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    def plan_handler(req: AgentRequest) -> AgentResult:
        art = Artifact(
            id="plan-1",
            type="PLAN",
            name="PLAN.md",
            version="1",
            content={"format": "markdown", "text": "# Plan\n"},
            created_by="agent-plan",
            created_at=_NOW,
        )
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-plan",
            status="SUCCESS",
            output={"summary": "plan"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    def task_handler(req: AgentRequest) -> AgentResult:
        art = Artifact(
            id="task-1",
            type="TASK",
            name="TASK.json",
            version="1",
            content={
                "format": "json",
                "tasks": [
                    {
                        "id": "T1",
                        "title": "Task 1",
                        "milestoneRef": "M1",
                        "description": "Do T1",
                        "acceptanceCriteria": ["AC1"],
                        "dependsOn": [],
                        "expectedFiles": ["src/a.py"],
                        "verificationHint": "pytest -q",
                    }
                ],
            },
            created_by="agent-task",
            created_at=_NOW,
        )
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-task",
            status="SUCCESS",
            output={"summary": "tasks"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    def impl_handler(req: AgentRequest) -> AgentResult:
        if impl_result_override is not None:
            return impl_result_override(req)
        art = _code_artifact(
            f"code-{next(ids)}",
            changes,
            base_ref=base_ref,
            extra_meta=extra_code_meta,
        )
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-implement",
            status="SUCCESS",
            output={"summary": "ok"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    def review_handler(req: AgentRequest) -> AgentResult:
        review_requests.append(req)
        code = next(a for a in req.artifacts if a.type == "CODE")
        verdict = next(verdict_iter, "APPROVE")
        findings = (
            [{"severity": "ERROR", "path": "src/a.py", "line": 1, "description": "fix me"}]
            if verdict == "CHANGES_REQUESTED"
            else []
        )
        art = Artifact(
            id=f"rev-{next(ids)}",
            type="CODE_REVIEW",
            name="CODE_REVIEW.md",
            version="1",
            content={"format": "json", "review": {"verdict": verdict, "findings": findings}},
            created_by="agent-review",
            created_at=_NOW,
            metadata={
                "taskItemId": "T1",
                "baseRef": base_ref,
                "specArtifactId": "spec-1",
                "specVersion": "1",
                "planArtifactId": "plan-1",
                "planVersion": "1",
                "taskArtifactId": "task-1",
                "taskVersion": "1",
                "codeArtifactId": code.id,
                "codeVersion": code.version,
            },
        )
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-review",
            status="SUCCESS",
            output={"verdict": verdict},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    def test_handler(req: AgentRequest) -> AgentResult:
        code = next(a for a in req.artifacts if a.type == "CODE")
        art = Artifact(
            id=f"tst-{next(ids)}",
            type="TEST_REPORT",
            name="TEST_REPORT.json",
            version="1",
            content={"format": "json", "report": {"verdict": "PASS", "summary": "ok"}},
            created_by="agent-test",
            created_at=_NOW,
            metadata={
                "taskItemId": "T1",
                "baseRef": base_ref,
                "specArtifactId": "spec-1",
                "specVersion": "1",
                "planArtifactId": "plan-1",
                "planVersion": "1",
                "taskArtifactId": "task-1",
                "taskVersion": "1",
                "codeArtifactId": code.id,
                "codeVersion": code.version,
            },
        )
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "PASS"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    def default_fix_handler(req: AgentRequest) -> AgentResult:
        code = next(a for a in req.artifacts if a.type == "CODE")
        next_ver = str(int(code.version) + 1)
        art = _code_artifact(
            f"code-{next(ids)}",
            [{"path": "src/a.py", "operation": "create", "content": "x = 2\n"}],
            base_ref=base_ref,
            extra_meta={"revisionOf": code.id},
        ).model_copy(update={"version": next_ver, "created_by": "agent-fix"})
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-fix",
            status="SUCCESS",
            output={"summary": "fixed"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=1, attempt=1),
        )

    registry = AgentRegistry()
    registry.register(_StubAgent("spec", spec_handler))
    registry.register(_StubAgent("plan", plan_handler))
    registry.register(_StubAgent("task", task_handler))
    registry.register(_StubAgent("implement", impl_handler))
    registry.register(_StubAgent("review", review_handler))
    registry.register(_StubAgent("test", test_handler))
    registry.register(_StubAgent("fix", fix_handler_override or default_fix_handler))
    store = InMemoryStore()
    orch = Orchestrator(
        definition=_workflow_def(),
        registry=registry,
        store=store,
        clock=lambda: _NOW,
        new_id=lambda: f"id-{next(ids)}",
        code_loop=CodeLoopPolicy(max_fixes=max_fixes),
    )
    if sandbox is not None:
        _configure_static_gate(orch, sandbox)
    run = orch.start(
        task_id="T1",
        project_id="p1",
        inputs={"impl": {"taskItemId": "T1", "ref": base_ref}},
        context={
            "project": {"id": "p1", "name": "P1", "configuration": project_cfg},
            "baseRef": base_ref,
        },
    )
    current = orch.tick(run.id)
    while current.state.stage not in ("COMPLETED", "FAILED", "CODE_FIX_ESCALATED"):
        current = orch.tick(current.id)
    if return_orch:
        return store.get_execution(current.id), review_requests, (store, orch)
    return store.get_execution(current.id), review_requests, store


@pytest.mark.parametrize(
    "project_cfg",
    [
        {},
        {
            "staticGate": {"mode": "off"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
    ],
    ids=["absent-static-checks", "mode-off"],
)
def test_no_static_checks_and_off_mode_unchanged_and_golden_matches(
    project_cfg: dict[str, Any],
) -> None:
    golden = GOLDEN_DIR / "review.txt"
    assert serialize(CAPTURES["review"]()) == golden.read_text(encoding="utf-8")
    sandbox = _SpySandbox(lambda cmds, _cs, _ref: SandboxResult(commands=()))
    if project_cfg:
        run, review_reqs, _ = _run_to_end(
            project_cfg=project_cfg,
            changes=[{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}],
            sandbox=sandbox,
        )
        assert len(sandbox.calls) == 0
    else:
        run, review_reqs, _ = _run_to_end(
            project_cfg=project_cfg,
            changes=[{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}],
            sandbox=None,
        )
    assert run.state.stage == "COMPLETED"
    assert len(review_reqs) == 1
    assert "_staticGatePassed" not in review_reqs[0].context


def test_observe_mode_runs_checks_records_telemetry_without_blocking_review() -> None:
    sandbox = _SpySandbox(
        lambda _cmds, _cs, _ref: SandboxResult(
            commands=(
                CommandResult(
                    exit_code=1,
                    stdout="src/a.py:1:1: F401 `os` imported but unused\n",
                    stderr="",
                    duration_ms=5,
                ),
            )
        )
    )
    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "observe"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "create", "content": "import os\n"}],
        sandbox=sandbox,
    )
    assert run.state.stage == "COMPLETED"
    assert len(sandbox.calls) >= 1
    assert len(review_reqs) == 1
    assert "_staticGatePassed" not in review_reqs[0].context
    sg = run.context.get("staticGate")
    assert sg is not None
    assert sg["observed"] == 1
    assert sg["observedViolations"] == 1


def test_observe_mode_checks_tamper_before_running_tools() -> None:
    sandbox = _SpySandbox(lambda _cmds, _cs, _ref: SandboxResult(commands=()))
    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "observe"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "pyproject.toml", "operation": "modify", "content": "[tool.ruff]\n"}],
        sandbox=sandbox,
    )
    assert run.state.stage == "COMPLETED"
    assert len(sandbox.calls) == 0
    assert len(review_reqs) == 1
    sg = run.context.get("staticGate")
    assert sg is not None
    assert sg["observed"] == 1
    assert sg["observedViolations"] == 1


def test_observe_pre_existing_violations_only_records_zero_observed_violations() -> None:
    def responder(_cmds: Sequence[CommandSpec], cs: ChangeSet, _ref: str) -> SandboxResult:
        del cs
        return SandboxResult(
            commands=(
                CommandResult(
                    exit_code=1,
                    stdout="src/a.py:1:1: F401 `os` imported but unused\n",
                    stderr="",
                    duration_ms=5,
                ),
            )
        )

    sandbox = _SpySandbox(responder)
    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "observe"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "modify", "content": "import os\nx = 1\n"}],
        sandbox=sandbox,
    )
    assert run.state.stage == "COMPLETED"
    assert len(review_reqs) == 1
    sg = run.context.get("staticGate")
    assert sg is not None
    assert sg["observed"] == 1
    assert sg["observedViolations"] == 0


def test_observe_one_new_violation_added_records_one_observed_violation() -> None:
    def responder(_cmds: Sequence[CommandSpec], cs: ChangeSet, _ref: str) -> SandboxResult:
        if not cs.changes:
            return SandboxResult(
                commands=(
                    CommandResult(
                        exit_code=1,
                        stdout="src/a.py:1:1: F401 `os` imported but unused\n",
                        stderr="",
                        duration_ms=5,
                    ),
                )
            )
        return SandboxResult(
            commands=(
                CommandResult(
                    exit_code=1,
                    stdout=(
                        "src/a.py:1:1: F401 `os` imported but unused\n"
                        "src/a.py:2:1: F401 `sys` imported but unused\n"
                    ),
                    stderr="",
                    duration_ms=5,
                ),
            )
        )

    sandbox = _SpySandbox(responder)
    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "observe"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "modify", "content": "import os\nimport sys\n"}],
        sandbox=sandbox,
    )
    assert run.state.stage == "COMPLETED"
    assert len(review_reqs) == 1
    sg = run.context.get("staticGate")
    assert sg is not None
    assert sg["observed"] == 1
    assert sg["observedViolations"] == 1


def test_observe_base_ref_cache_isolated_across_refs() -> None:
    refs_checked_on_base: list[str] = []

    def responder(_cmds: Sequence[CommandSpec], cs: ChangeSet, ref: str) -> SandboxResult:
        if not cs.changes:
            refs_checked_on_base.append(ref)
            return SandboxResult(
                commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=1),)
            )
        return SandboxResult(
            commands=(
                CommandResult(
                    exit_code=1,
                    stdout="src/a.py:1:1: F401 `os` imported but unused\n",
                    stderr="",
                    duration_ms=5,
                ),
            )
        )

    sandbox = _SpySandbox(responder)
    cfg = {
        "staticGate": {"mode": "observe"},
        "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
    }
    changes = [{"path": "src/a.py", "operation": "modify", "content": "import os\n"}]
    _run_to_end(project_cfg=cfg, changes=changes, sandbox=sandbox, base_ref="main")
    _run_to_end(project_cfg=cfg, changes=changes, sandbox=sandbox, base_ref="feature-x")
    assert "main" in refs_checked_on_base
    assert "feature-x" in refs_checked_on_base


def test_write_capable_tool_runs_in_isolated_sandbox_without_mutating_run_tree(
    tmp_path: Path,
) -> None:
    src_file = tmp_path / "src" / "a.py"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("x=1\n", encoding="utf-8")
    sandbox = _SpySandbox(
        lambda _cmds, _cs, _ref: SandboxResult(
            commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=3),)
        )
    )
    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "observe"},
            "staticChecks": [{"name": "fmt", "argv": ["ruff", "format", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "modify", "content": "x=1\n"}],
        sandbox=sandbox,
    )
    assert run.state.stage == "COMPLETED"
    assert len(review_reqs) == 1
    assert len(sandbox.calls) >= 1
    assert src_file.read_text(encoding="utf-8") == "x=1\n"


def test_static_gate_skipped_when_blocked_by_secret_gate() -> None:
    sandbox = _SpySandbox(lambda _cmds, _cs, _ref: SandboxResult(commands=()))

    def fail_impl(req: AgentRequest) -> AgentResult:
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-implement",
            status="FAILED",
            output={},
            artifacts=[],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "observe"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[],
        sandbox=sandbox,
        impl_result_override=fail_impl,
    )
    assert run.state.stage == "FAILED"
    assert len(sandbox.calls) == 0
    assert len(review_reqs) == 0


def test_static_gate_excludes_syntax_diagnostic_files_in_observe() -> None:
    sandbox = _SpySandbox(
        lambda _cmds, _cs, _ref: SandboxResult(
            commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=3),)
        )
    )
    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "observe"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[
            {"path": "src/broken.py", "operation": "create", "content": "def f()\n"},
            {"path": "src/ok.py", "operation": "create", "content": "x = 1\n"},
        ],
        sandbox=sandbox,
        extra_code_meta={
            "syntaxGate": {"diagnostics": [{"path": "src/broken.py", "line": 1, "message": "err"}]}
        },
    )
    assert run.state.stage == "COMPLETED"
    assert len(review_reqs) == 1
    assert len(sandbox.calls) >= 1
    passed_argv = sandbox.calls[0][0][0].argv
    assert "src/ok.py" in passed_argv
    assert "src/broken.py" not in passed_argv


def test_static_gate_delete_only_and_exclude_paths_skip_when_no_candidate_files() -> None:
    sandbox = _SpySandbox(lambda _cmds, _cs, _ref: SandboxResult(commands=()))
    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "observe", "excludePaths": ["generated/**"]},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[
            {"path": "src/old.py", "operation": "delete"},
            {"path": "generated/gen.py", "operation": "create", "content": "x = 1\n"},
        ],
        sandbox=sandbox,
    )
    assert run.state.stage == "COMPLETED"
    assert len(review_reqs) == 1
    assert len(sandbox.calls) == 0
    sg = run.context.get("staticGate")
    assert sg is not None
    assert sg["skipped"] == 1
    assert sg["skipReason"] == "all_files_excluded"


def test_static_checks_without_sandbox_logs_warning_and_skips(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        run, review_reqs, _ = _run_to_end(
            project_cfg={
                "staticGate": {"mode": "observe"},
                "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
            },
            changes=[{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}],
            sandbox=None,
        )
    assert run.state.stage == "COMPLETED"
    assert len(review_reqs) == 1
    assert any(
        "no_sandbox" in rec.message or "sandbox" in rec.message.lower() for rec in caplog.records
    )
    sg = run.context.get("staticGate")
    assert sg is not None
    assert sg["skipped"] == 1
    assert sg["skipReason"] == "no_sandbox"


def test_enforce_violations_skip_review_and_route_to_fix_with_line_window() -> None:
    fix_requests: list[AgentRequest] = []
    calls = count(1)

    def responder(_cmds: Sequence[CommandSpec], cs: ChangeSet, _ref: str) -> SandboxResult:
        del cs
        if next(calls) == 1:
            return SandboxResult(
                commands=(
                    CommandResult(
                        exit_code=1,
                        stdout="src/a.py:1:1: F401 `os` imported but unused\n",
                        stderr="",
                        duration_ms=5,
                    ),
                )
            )
        return SandboxResult(
            commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=5),)
        )

    def spy_fix(req: AgentRequest) -> AgentResult:
        fix_requests.append(req)
        code = next(a for a in req.artifacts if a.type == "CODE")
        art = _code_artifact(
            "code-fixed-1",
            [{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}],
            extra_meta={"revisionOf": code.id},
        ).model_copy(update={"version": "2", "created_by": "agent-fix"})
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-fix",
            status="SUCCESS",
            output={"summary": "fixed"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=1, attempt=1),
        )

    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "enforce"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "create", "content": "import os\n"}],
        sandbox=_SpySandbox(responder),
        fix_handler_override=spy_fix,
    )
    assert run.state.stage == "COMPLETED"
    assert len(fix_requests) == 1
    assert len(review_reqs) == 1
    rev_art = next(a for a in fix_requests[0].artifacts if a.type == "CODE_REVIEW")
    assert rev_art.created_by == "static-gate"
    finding = rev_art.content["review"]["findings"][0]
    assert "001 | import os" in (finding.get("suggestion") or "")


def test_static_gate_code_review_artifact_has_distinct_created_by() -> None:
    calls = count(1)

    def responder(_cmds: Sequence[CommandSpec], _cs: ChangeSet, _ref: str) -> SandboxResult:
        code = 1 if next(calls) == 1 else 0
        stdout = "src/a.py:1:1: F401 unused\n" if code == 1 else ""
        return SandboxResult(
            commands=(CommandResult(exit_code=code, stdout=stdout, stderr="", duration_ms=2),)
        )

    run, _, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "enforce"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "create", "content": "import os\n"}],
        sandbox=_SpySandbox(responder),
    )
    static_reviews = [
        a
        for a in run.artifact_history.values()
        if a.type == "CODE_REVIEW" and a.created_by == "static-gate"
    ]
    assert len(static_reviews) == 1


def test_enforce_counts_max_fixes_and_escalates() -> None:
    calls = count(1)

    def responder(_cmds: Sequence[CommandSpec], _cs: ChangeSet, _ref: str) -> SandboxResult:
        idx = next(calls)
        code = f"E{idx}01"
        return SandboxResult(
            commands=(
                CommandResult(
                    exit_code=1,
                    stdout=f"src/a.py:1:1: {code} err {idx}\n",
                    stderr="",
                    duration_ms=2,
                ),
            )
        )

    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "enforce"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "create", "content": "import os\n"}],
        sandbox=_SpySandbox(responder),
        max_fixes=1,
    )
    assert run.state.stage == "CODE_FIX_ESCALATED"
    assert len(review_reqs) == 0


def test_enforce_repeated_static_violations_trigger_no_progress() -> None:
    fix_requests: list[AgentRequest] = []

    def responder(_cmds: Sequence[CommandSpec], _cs: ChangeSet, _ref: str) -> SandboxResult:
        return SandboxResult(
            commands=(
                CommandResult(
                    exit_code=1,
                    stdout="src/a.py:1:1: F401 `os` unused\n",
                    stderr="",
                    duration_ms=2,
                ),
            )
        )

    def spy_fix(req: AgentRequest) -> AgentResult:
        fix_requests.append(req)
        code = next(a for a in req.artifacts if a.type == "CODE")
        ver = str(int(code.version) + 1)
        art = _code_artifact(
            f"code-fix-{ver}",
            [{"path": "src/a.py", "operation": "create", "content": f"import os  # v{ver}\n"}],
            extra_meta={"revisionOf": code.id},
        ).model_copy(update={"version": ver, "created_by": "agent-fix"})
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-fix",
            status="SUCCESS",
            output={"summary": "attempt"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=1, attempt=1),
        )

    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "enforce"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "create", "content": "import os\n"}],
        sandbox=_SpySandbox(responder),
        fix_handler_override=spy_fix,
        max_fixes=4,
    )
    assert run.state.stage == "CODE_FIX_ESCALATED"
    assert len(fix_requests) < 4
    assert len(review_reqs) == 0


def test_enforce_pre_existing_base_ref_violations_pass_and_one_new_routes_one_finding() -> None:
    def responder_pre(_cmds: Sequence[CommandSpec], _cs: ChangeSet, _ref: str) -> SandboxResult:
        return SandboxResult(
            commands=(
                CommandResult(
                    exit_code=1,
                    stdout="src/a.py:1:1: F401 `os` unused\n",
                    stderr="",
                    duration_ms=2,
                ),
            )
        )

    run_pre, review_pre, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "enforce"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "modify", "content": "import os\nx = 1\n"}],
        sandbox=_SpySandbox(responder_pre),
    )
    assert run_pre.state.stage == "COMPLETED"
    assert len(review_pre) == 1
    assert run_pre.context["staticGate"]["passed"] == 1

    fix_requests: list[AgentRequest] = []

    def responder_new(_cmds: Sequence[CommandSpec], cs: ChangeSet, _ref: str) -> SandboxResult:
        if not cs.changes:
            return SandboxResult(
                commands=(
                    CommandResult(
                        exit_code=1,
                        stdout="src/a.py:1:1: F401 `os` unused\n",
                        stderr="",
                        duration_ms=2,
                    ),
                )
            )
        if any("import sys" in (c.content or "") for c in cs.changes):
            return SandboxResult(
                commands=(
                    CommandResult(
                        exit_code=1,
                        stdout="src/a.py:1:1: F401 `os` unused\nsrc/a.py:2:1: F401 `sys` unused\n",
                        stderr="",
                        duration_ms=2,
                    ),
                )
            )
        return SandboxResult(
            commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=2),)
        )

    def spy_fix(req: AgentRequest) -> AgentResult:
        fix_requests.append(req)
        code = next(a for a in req.artifacts if a.type == "CODE")
        art = _code_artifact(
            "code-fixed-new",
            [{"path": "src/a.py", "operation": "modify", "content": "import os\nx = 1\n"}],
            extra_meta={"revisionOf": code.id},
        ).model_copy(update={"version": "2", "created_by": "agent-fix"})
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-fix",
            status="SUCCESS",
            output={"summary": "removed sys"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=1, attempt=1),
        )

    run_new, _, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "enforce"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "modify", "content": "import os\nimport sys\n"}],
        sandbox=_SpySandbox(responder_new),
        fix_handler_override=spy_fix,
    )
    assert run_new.state.stage == "COMPLETED"
    assert len(fix_requests) == 1
    rev_art = next(a for a in fix_requests[0].artifacts if a.type == "CODE_REVIEW")
    assert len(rev_art.content["review"]["findings"]) == 1


def test_enforce_passed_note_scoped_to_code_version_and_cleared_on_new_code() -> None:
    calls = count(1)

    def responder(_cmds: Sequence[CommandSpec], _cs: ChangeSet, _ref: str) -> SandboxResult:
        if next(calls) == 1:
            return SandboxResult(
                commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=2),)
            )
        return SandboxResult(
            commands=(CommandResult(exit_code=2, stdout="", stderr="ruff crashed", duration_ms=2),)
        )

    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "enforce"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}],
        sandbox=_SpySandbox(responder),
        review_verdicts=["CHANGES_REQUESTED", "APPROVE"],
    )
    assert run.state.stage == "COMPLETED"
    assert len(review_reqs) == 2
    first_code = next(a for a in review_reqs[0].artifacts if a.type == "CODE")
    assert review_reqs[0].context.get("_staticGatePassed") == {
        "codeArtifactId": first_code.id,
        "codeVersion": "1",
        "checks": ["ruff"],
    }
    assert "_staticGatePassed" not in review_reqs[1].context


def test_enforce_tamper_hard_fails_without_llm_repair_and_resume_safe() -> None:
    fix_calls: list[AgentRequest] = []
    sandbox = _SpySandbox(lambda _cmds, _cs, _ref: SandboxResult(commands=()))

    def spy_fix(req: AgentRequest) -> AgentResult:
        fix_calls.append(req)
        raise AssertionError("FixAgent must not run on tamper")

    run, review_reqs, store_and_orch = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "enforce"},
            "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
        },
        changes=[{"path": "pyproject.toml", "operation": "modify", "content": "[tool.ruff]\n"}],
        sandbox=sandbox,
        fix_handler_override=spy_fix,
        return_orch=True,
    )
    assert run.state.stage == "FAILED"
    assert run.errors[-1].code == "STATIC_GATE_CONFIG_TAMPERED"
    assert len(fix_calls) == 0
    assert len(review_reqs) == 0
    assert len(sandbox.calls) == 0
    assert any(
        a.type == "CODE_REVIEW" and a.created_by == "static-gate"
        for a in run.artifact_history.values()
    )
    _, orch = store_and_orch
    resumed = orch.resume_failed(run.id)
    assert "CODE" not in resumed.artifacts


def test_enforce_mixed_violations_and_infra_failure_blocks_review() -> None:
    calls = count(1)

    def responder(cmds: Sequence[CommandSpec], _cs: ChangeSet, _ref: str) -> SandboxResult:
        if next(calls) <= 2:
            if cmds[0].argv[0] == "ruff":
                return SandboxResult(
                    commands=(
                        CommandResult(
                            exit_code=1,
                            stdout="src/a.py:1:1: F401 unused\n",
                            stderr="",
                            duration_ms=2,
                        ),
                    )
                )
            return SandboxResult(
                commands=(
                    CommandResult(exit_code=2, stdout="", stderr="mypy crashed", duration_ms=2),
                )
            )
        return SandboxResult(
            commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=2),)
        )

    run, review_reqs, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "enforce"},
            "staticChecks": [
                {"name": "ruff", "argv": ["ruff", "check", "{files}"]},
                {"name": "mypy", "argv": ["mypy", "{files}"]},
            ],
        },
        changes=[{"path": "src/a.py", "operation": "create", "content": "import os\n"}],
        sandbox=_SpySandbox(responder),
    )
    assert run.state.stage == "COMPLETED"
    assert len(review_reqs) == 1
    static_reviews = [
        a
        for a in run.artifact_history.values()
        if a.type == "CODE_REVIEW" and a.created_by == "static-gate"
    ]
    assert len(static_reviews) == 1


def test_enforce_total_timeout_marks_remaining_checks_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticks = iter([0.0, 5.0, 100.0])
    monkeypatch.setattr("asf.orchestrator.static_gate_runner.time.monotonic", lambda: next(ticks))
    sandbox = _SpySandbox(
        lambda _cmds, _cs, _ref: SandboxResult(
            commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=1),)
        )
    )
    run, _, _ = _run_to_end(
        project_cfg={
            "staticGate": {"mode": "enforce", "totalTimeoutSeconds": 10},
            "staticChecks": [
                {"name": "ruff", "argv": ["ruff", "check", "{files}"]},
                {"name": "mypy", "argv": ["mypy", "{files}"]},
            ],
        },
        changes=[{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}],
        sandbox=sandbox,
    )
    per_check = run.context["staticGate"]["perCheck"]
    assert len(sandbox.calls) == 1
    assert per_check[1]["status"] == "timeout"


def test_crash_mid_gate_recovers_into_reviewing_fail_open() -> None:
    from asf.state_machine.machine import RunState

    ids = count(1)
    review_reqs: list[AgentRequest] = []
    store = InMemoryStore()

    def noop_handler(_req: AgentRequest) -> AgentResult:
        raise AssertionError("Should not run")

    def review_handler(req: AgentRequest) -> AgentResult:
        review_reqs.append(req)
        code = next(a for a in req.artifacts if a.type == "CODE")
        art = Artifact(
            id="rev-rec-1",
            type="CODE_REVIEW",
            name="CODE_REVIEW.md",
            version="1",
            content={"format": "json", "review": {"verdict": "APPROVE", "findings": []}},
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
        )
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-review",
            status="SUCCESS",
            output={"verdict": "APPROVE"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    def test_handler(req: AgentRequest) -> AgentResult:
        code = next(a for a in req.artifacts if a.type == "CODE")
        art = Artifact(
            id="tst-rec-1",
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
        )
        return AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "PASS"},
            artifacts=[art],
            metrics=RunMetrics(duration_seconds=0.01, revision_count=0, attempt=1),
        )

    registry = AgentRegistry()
    registry.register(_StubAgent("spec", noop_handler))
    registry.register(_StubAgent("plan", noop_handler))
    registry.register(_StubAgent("task", noop_handler))
    registry.register(_StubAgent("implement", noop_handler))
    registry.register(_StubAgent("review", review_handler))
    registry.register(_StubAgent("test", test_handler))
    orch = Orchestrator(
        definition=_workflow_def(),
        registry=registry,
        store=store,
        clock=lambda: _NOW,
        new_id=lambda: f"id-{next(ids)}",
        code_loop=CodeLoopPolicy(max_fixes=2),
    )
    run = orch.start(
        task_id="T1",
        project_id="p1",
        inputs={"impl": {"taskItemId": "T1", "ref": "main"}},
        context={"project": {"id": "p1", "name": "P1", "configuration": {}}},
    )
    task_art = Artifact(
        id="task-1",
        type="TASK",
        name="TASK.json",
        version="1",
        content={
            "format": "json",
            "tasks": [
                {
                    "id": "T1",
                    "title": "Task 1",
                    "milestoneRef": "M1",
                    "description": "Do T1",
                    "acceptanceCriteria": ["AC1"],
                    "dependsOn": [],
                    "expectedFiles": ["src/a.py"],
                    "verificationHint": "pytest -q",
                }
            ],
        },
        created_by="agent-task",
        created_at=_NOW,
    )
    spec_art = Artifact(
        id="spec-1",
        type="SPEC",
        name="SPEC.md",
        version="1",
        content={"format": "markdown", "text": "# Spec\n"},
        created_by="agent-spec",
        created_at=_NOW,
    )
    plan_art = Artifact(
        id="plan-1",
        type="PLAN",
        name="PLAN.md",
        version="1",
        content={"format": "markdown", "text": "# Plan\n"},
        created_by="agent-plan",
        created_at=_NOW,
    )
    code_art = _code_artifact(
        "code-rec-1", [{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}]
    )
    with orch._edit(run.id) as live:
        live.artifacts["SPEC"] = spec_art
        live.artifacts["PLAN"] = plan_art
        live.artifacts["TASK"] = task_art
        live.artifacts["CODE"] = code_art
        live.task_order = ["T1"]
        live.in_flight = "req-crash"
        live.state = RunState(stage="REVIEWING")
    recovered = orch.recover(run.id, reason="crash recovery", retry_interrupted=True)
    assert recovered.state.stage == "REVIEWING"
    current = orch.tick(recovered.id)
    while current.state.stage not in ("COMPLETED", "FAILED"):
        current = orch.tick(current.id)
    assert current.state.stage == "COMPLETED"
    assert len(review_reqs) == 1


@pytest.mark.parametrize(
    "branch_kind",
    ["passed", "violations", "infra_failure", "no_sandbox", "excluded", "exception", "cancel"],
)
def test_static_gate_invariant_all_branches_and_cancel(
    branch_kind: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import asyncio

    def responder(_cmds: Sequence[CommandSpec], _cs: ChangeSet, _ref: str) -> SandboxResult:
        if branch_kind == "exception":
            raise RuntimeError("sandbox exploded")
        if branch_kind == "cancel":
            raise asyncio.CancelledError()
        if branch_kind == "passed":
            return SandboxResult(
                commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=1),)
            )
        if branch_kind == "violations":
            return SandboxResult(
                commands=(
                    CommandResult(
                        exit_code=1,
                        stdout="src/a.py:1:1: F401 unused\n",
                        stderr="",
                        duration_ms=1,
                    ),
                )
            )
        return SandboxResult(
            commands=(CommandResult(exit_code=2, stdout="", stderr="crashed", duration_ms=1),)
        )

    changes = (
        [{"path": "src/old.py", "operation": "delete"}]
        if branch_kind == "excluded"
        else [{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}]
    )
    sandbox = None if branch_kind == "no_sandbox" else _SpySandbox(responder)
    with caplog.at_level(logging.INFO, logger="asf.orchestrator.static_gate_runner"):
        if branch_kind in ("exception", "cancel"):
            with contextlib.suppress(BaseException):
                _run_to_end(
                    project_cfg={
                        "staticGate": {"mode": "enforce"},
                        "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
                    },
                    changes=changes,
                    sandbox=sandbox,
                )
        else:
            _run_to_end(
                project_cfg={
                    "staticGate": {"mode": "enforce"},
                    "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
                },
                changes=changes,
                sandbox=sandbox,
                max_fixes=0 if branch_kind == "violations" else 2,
            )
    gate_records = [r for r in caplog.records if hasattr(r, "static_gate")]
    assert gate_records, "Expected structured static_gate log record via finally"
    sg = gate_records[-1].static_gate
    assert (
        sg["checked"]
        == sg["passed"] + sg["blockedReview"] + sg["infraFailures"] + sg["observed"] + sg["skipped"]
    )


def test_static_gate_persisted_telemetry_and_map_event() -> None:
    from asf.agents._shared import map_emit
    from asf.models.map_tap import set_default_map_tap, set_map_event_delivery
    from tests.unit.test_map_tap import RecordingTap

    assert hasattr(map_emit, "emit_static_gate"), "emit_static_gate is not implemented"
    tap = RecordingTap()
    set_default_map_tap(tap)
    set_map_event_delivery(lambda target_tap, ev: target_tap.emit(ev))
    try:
        run, _, _ = _run_to_end(
            project_cfg={
                "staticGate": {"mode": "enforce"},
                "staticChecks": [{"name": "ruff", "argv": ["ruff", "check", "{files}"]}],
            },
            changes=[{"path": "src/a.py", "operation": "create", "content": "x = 1\n"}],
            sandbox=_SpySandbox(
                lambda _c, _cs, _r: SandboxResult(
                    commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=4),)
                )
            ),
        )
    finally:
        set_map_event_delivery(None)
        set_default_map_tap(None)
    sg = run.context["staticGate"]
    assert "reviewCallsSaved" in sg
    assert "staticGateFixRounds" in sg
    assert sg["perCheck"][0]["name"] == "ruff"
    gate_events = [e for e in tap.events if e.type == "gate" and e.station == "gates"]
    assert gate_events
    assert "x = 1" not in gate_events[0].label
