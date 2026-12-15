from __future__ import annotations

import difflib
from datetime import UTC, datetime

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.service.review_state import escalation_waiting
from asf.contracts.models import AgentResult, Artifact, RunMetrics
from asf.orchestrator import CodeLoopPolicy, Orchestrator
from asf.orchestrator import fix_diagnostics as fd
from asf.orchestrator.code_loop import (
    ESCALATED_STAGE,
    FIX_STAGE,
    FIX_STEP,
    TEST_ESCALATED_STAGE,
)
from asf.orchestrator.engine import _comparable_settings
from asf.orchestrator.execution import WorkflowExecution
from asf.state_machine import RunState
from asf.storage.memory import InMemoryStore
from tests.unit.test_fix_diagnostics import (
    _approve_review,
    _build_orchestrator,
    _code_artifact,
    _code_loop_definition,
    _drive,
    _start_run,
    _test_artifact,
)
from tests.unit.test_orchestrator import NOW


def _dummy_report(stdout: str, stderr: str, exit_code: int = 1) -> Artifact:
    return Artifact(
        id="rep-1",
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
                        "exitCode": exit_code,
                        "stdout": stdout,
                        "stderr": stderr,
                    }
                ],
            },
            "text": "FAIL",
        },
        created_by="agent-test",
        created_at=NOW,
    )


def _dummy_code(
    changes: list[dict[str, str]], *, version: str = "1", art_id: str = "code-1"
) -> Artifact:
    return Artifact(
        id=art_id,
        type="CODE",
        name="Code",
        version=version,
        content={"format": "json", "changeSet": {"changes": changes}, "text": "code"},
        created_by="agent-implement",
        created_at=NOW,
    )


def test_audit_1_pytest_timing_difference_should_match() -> None:
    log_a = "FAILED tests/unit/test_a.py::test_one - AssertionError\n1 failed in 1.23s\n"
    log_b = "FAILED tests/unit/test_a.py::test_one - AssertionError\n1 failed in 4.56s\n"
    sig_a = fd.failure_signature(_dummy_report(log_a, ""))
    sig_b = fd.failure_signature(_dummy_report(log_b, ""))
    assert sig_a is not None
    assert sig_a == sig_b


def test_audit_2a_same_path_op_different_content_not_identical() -> None:
    a = _dummy_code([{"path": "a.py", "operation": "create", "content": "x = 1\n"}], version="1")
    b = _dummy_code([{"path": "a.py", "operation": "create", "content": "x = 2\n"}], version="2")
    assert fd.is_identical_fix(a, b) is False


def test_audit_2b_same_content_different_file_order_is_identical() -> None:
    order_1 = _dummy_code(
        [
            {"path": "a.py", "operation": "create", "content": "x = 1\n"},
            {"path": "b.py", "operation": "create", "content": "y = 2\n"},
        ],
        version="1",
    )
    order_2 = _dummy_code(
        [
            {"path": "b.py", "operation": "create", "content": "y = 2\n"},
            {"path": "a.py", "operation": "create", "content": "x = 1\n"},
        ],
        version="2",
    )
    assert fd.is_identical_fix(order_1, order_2) is True


def test_audit_2_fingerprint_preserves_exact_crlf_bytes() -> None:
    lf = _dummy_code([{"path": "a.py", "operation": "create", "content": "x = 1\n"}])
    crlf = _dummy_code([{"path": "a.py", "operation": "create", "content": "x = 1\r\n"}])
    assert fd.is_identical_fix(lf, crlf) is False


def test_audit_2c_aba_cycle_should_be_detected() -> None:
    from asf.contracts.models import AgentResult, RunMetrics

    v_a = [{"path": "src/app.py", "operation": "create", "content": "x = 1\n"}]
    v_b = [{"path": "src/app.py", "operation": "create", "content": "x = 2\n"}]
    orch, _ = _build_orchestrator(
        implement_fn=lambda req, _n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-implement",
            status="SUCCESS",
            output={},
            artifacts=[_code_artifact(req, artifact_id="code-1", version="1", changes=v_a)],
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
                            "stderr": f"FAILED tests/test_app.py::test_{n} - AssertionError",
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
                    changes=v_b if n == 1 else v_a,
                    revision_of=(
                        next((a.id for a in req.artifacts if a.type == "CODE"), f"code-{n}")
                    ),
                    created_by="agent-fix",
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
    )
    run = _start_run(orch)
    orch._code_loop = orch._code_loop.model_copy(update={"rollback_on_regression": False})  # type: ignore[union-attr]
    final = _drive(orch, run.id)
    assert final.state.stage == ESCALATED_STAGE
    esc = [
        o.event
        for o in final.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc and esc[-1].metadata.get("reason") == "FIX_NO_PROGRESS"


def test_audit_3_pre_change_stored_run_loads_resumes_and_cancels() -> None:
    store = InMemoryStore()
    orch_base, _ = _build_orchestrator(
        implement_fn=lambda r, n: None,
        review_fn=_approve_review,
        test_fn=lambda r, n: None,
        fix_fn=lambda r, n: None,
    )
    # Pre-change (HEAD) serialized WorkflowExecution at CODE_FIX and CODE_FIX_ESCALATED
    pre_change_settings = {
        "approvalPolicy": None,
        "codeLoop": {"max_fixes": 3, "all_task_items": False, "fix_retry_policy": None},
    }
    for stage, revs, run_id in (
        (FIX_STAGE, {FIX_STEP: 1}, "legacy-fix-run"),
        (ESCALATED_STAGE, {FIX_STEP: 3}, "legacy-esc-run"),
    ):
        stored = WorkflowExecution.model_validate(
            {
                "id": run_id,
                "task_id": "t1",
                "project_id": "p1",
                "state": {"stage": stage, "revisions": revs},
                "definition": _code_loop_definition().to_contract(),
                "settings": pre_change_settings,
                "started_at": NOW.isoformat(),
                "updated_at": NOW.isoformat(),
            }
        )
        store.create_execution(stored)

    restarted = Orchestrator(
        _code_loop_definition(),
        orch_base._registry,
        clock=lambda: datetime(2026, 11, 2, 1, 0, tzinfo=UTC),
        new_id=orch_base._new_id,
        store=store,
        code_loop=CodeLoopPolicy(max_fixes=5, all_task_items=False),
    )
    assert _comparable_settings(pre_change_settings) == _comparable_settings(restarted._settings())
    assert restarted.get("legacy-fix-run").state.stage == FIX_STAGE
    resumed = restarted.resume("legacy-esc-run", reason="raise budget")
    assert resumed.state.stage == FIX_STAGE
    cancelled = restarted.cancel("legacy-fix-run")
    assert cancelled.state.stage == "CANCELLED"


def test_audit_4_real_code_bugs_should_not_be_classified_as_env_failure() -> None:
    code_contracts = _dummy_code(
        [{"path": "src/asf/contracts/models.py", "operation": "modify", "content": "x = 1\n"}]
    )
    rep_contracts = _dummy_report(
        "FAILED tests/unit/test_orchestrator.py::test_start - ValidationError: Field required",
        "",
    )
    rep_401 = _dummy_report("AssertionError: expected 200 OK, got 401 Unauthorized", "")
    rep_conn = _dummy_report(
        "FAILED tests/test_net.py::test_retry - AssertionError: got connection refused",
        "",
    )
    rep_cmd = _dummy_report(
        "FAILED tests/test_cli.py::test_err - AssertionError: command not found",
        "",
    )
    rep_import = _dummy_report("ModuleNotFoundError: No module named 'repo_internal_mod'", "")
    assert fd.classify_test_env_failure(rep_contracts, code_contracts)[0] is False
    assert fd.classify_test_env_failure(rep_401, code_contracts)[0] is False
    assert fd.classify_test_env_failure(rep_conn, code_contracts)[0] is False
    assert fd.classify_test_env_failure(rep_cmd, code_contracts)[0] is False
    assert fd.classify_test_env_failure(rep_import, code_contracts)[0] is False


def test_audit_5_env_failure_should_offer_operator_retest_actions() -> None:
    orch, _ = _build_orchestrator(
        implement_fn=lambda r, n: None,
        review_fn=_approve_review,
        test_fn=lambda r, n: None,
        fix_fn=lambda r, n: None,
    )
    run = _start_run(orch)
    with orch._edit(run.id) as live:
        live.state = RunState(stage=TEST_ESCALATED_STAGE, revisions={})
        orch._event(
            live,
            "WORKFLOW_ESCALATED",
            "Environment/baseline test failure",
            metadata={"reason": "ENV_FAILURE"},
        )
        waiting = escalation_waiting(live, None, {}, {"used": 0, "max": 3})
    assert waiting["escalationReason"] == "ENV_FAILURE"
    assert waiting["suggestedActions"] == ["resume", "replace_test_commands", "cancel"]
    assert "skip_tests" not in waiting["suggestedActions"]


def test_audit_6_resume_should_not_immediately_retrigger_unchanged_test() -> None:
    orch, _ = _build_orchestrator(
        implement_fn=lambda r, n: None,
        review_fn=_approve_review,
        test_fn=lambda r, n: None,
        fix_fn=lambda r, n: None,
    )
    run = _start_run(orch)
    rep1 = _dummy_report("FAILED tests/test_x.py::test_a - AssertionError: same", "")
    rep2 = Artifact(
        id="rep-2",
        type="TEST_REPORT",
        name="Test report",
        version="2",
        content=rep1.content,
        created_by="agent-test",
        created_at=NOW,
    )
    with orch._edit(run.id) as live:
        live.artifact_history[rep1.id] = rep1
        orch._event(
            live,
            "WORKFLOW_RESUMED",
            "Operator resumed",
            metadata={"beforeArtifactIds": list(live.artifact_history.keys())},
        )
        live.artifact_history[rep2.id] = rep2
        live.state = RunState(stage=FIX_STAGE, revisions={FIX_STEP: 1})
        assert fd.is_unchanged_test_failure(live, rep2) is False


def test_audit_7a_truncation_marker_on_large_output_and_diff() -> None:
    orch, _ = _build_orchestrator(
        implement_fn=lambda r, n: None,
        review_fn=_approve_review,
        test_fn=lambda r, n: None,
        fix_fn=lambda r, n: None,
    )
    run = _start_run(orch)
    big_text = "\n".join(f"line {i}" for i in range(500))
    c1 = _dummy_code(
        [{"path": f"f{i}.py", "operation": "create", "content": "a\n"} for i in range(10)],
        version="1",
        art_id="c1",
    )
    c2 = _dummy_code(
        [{"path": f"f{i}.py", "operation": "create", "content": big_text} for i in range(10)],
        version="2",
        art_id="c2",
    )
    rep = _dummy_report("", "\n".join(f"ERR line {i}" for i in range(500)))
    with orch._edit(run.id) as live:
        live.artifact_history[c1.id] = c1
        live.artifact_history[c2.id] = c2
        live.artifacts["TEST_REPORT"] = rep
        diag = fd.build_fix_diagnostics(live, "FIX_NO_PROGRESS")
    assert diag is not None
    assert "[truncated" in diag["testFailures"][0]["outputTail"]
    assert "[truncated" in diag["codeDiffs"][0]["diff"]


def test_audit_7b_escalation_waiting_recomputes_diff_every_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    real_unified_diff = difflib.unified_diff

    def counting_diff(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        return real_unified_diff(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(difflib, "unified_diff", counting_diff)
    orch, _ = _build_orchestrator(
        implement_fn=lambda r, n: None,
        review_fn=_approve_review,
        test_fn=lambda r, n: None,
        fix_fn=lambda r, n: None,
    )
    run = _start_run(orch)
    c1 = _dummy_code(
        [{"path": "a.py", "operation": "create", "content": "x = 1\n"}], version="1", art_id="c1"
    )
    c2 = _dummy_code(
        [{"path": "a.py", "operation": "create", "content": "x = 2\n"}], version="2", art_id="c2"
    )
    with orch._edit(run.id) as live:
        live.artifact_history[c1.id] = c1
        live.artifact_history[c2.id] = c2
        escalation_waiting(live, None, {}, {"used": 1, "max": 3})
        escalation_waiting(live, None, {}, {"used": 1, "max": 3})
    assert calls == 1


def test_audit_8a_pytest_exit_2_missing_external_module_blocks_without_fix() -> None:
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
                            "exitCode": 2,
                            "stdout": "",
                            "stderr": "ModuleNotFoundError: No module named 'fastapi'",
                        }
                    ],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        fix_fn=lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-fix",
            status="FAILED",
            output={},
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
    )
    run = _start_run(orch)
    orch._code_loop = orch._code_loop.model_copy(update={"rollback_on_regression": False})  # type: ignore[union-attr]
    final = _drive(orch, run.id)
    assert final.state.stage == TEST_ESCALATED_STAGE
    esc = [
        o.event
        for o in final.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc and esc[-1].metadata.get("reason") == "ENV_FAILURE"
    assert agents["fix"].calls == 0
    assert final.state.revisions.get(FIX_STEP, 0) == 0


def test_diff_redacts_before_char_truncation_and_cache() -> None:
    fd._DIFF_CACHE.clear()
    secret_prefix = "fake_char_tok_"
    fake_secret = f"Bearer {secret_prefix}{'A' * 24}"
    pad_lines = "".join(f"line_{i:03d} = {'a ' * 34}\n" for i in range(48))
    pad_tail = "pad = '123456789012345678901234567890123456789'\n"
    prev = _dummy_code([{"path": "cfg.py", "operation": "create", "content": ""}], version="1")
    curr = _dummy_code(
        [
            {
                "path": "cfg.py",
                "operation": "create",
                "content": f"{pad_lines}{pad_tail}auth = '{fake_secret}'\ntail = 1\n",
            }
        ],
        version="2",
    )
    first = fd._diff_pair(prev, curr)
    second = fd._diff_pair(prev, curr)
    assert first["diff"].endswith("\n[truncated diff]")
    assert secret_prefix not in first["diff"]
    assert secret_prefix not in second["diff"]
    assert "[REDACTED]" in first["diff"]
    assert len(fd._DIFF_CACHE) == 1
    cached = next(iter(fd._DIFF_CACHE.values()))
    assert secret_prefix not in cached["diff"]


def test_diff_redacts_before_line_truncation_and_cache() -> None:
    fd._DIFF_CACHE.clear()
    secret_prefix = "fake_line_tok_"
    fake_secret = f"Bearer {secret_prefix}{'B' * 24}"
    lines = [f"k_{i:03d} = {i}\n" for i in range(fd._MAX_DIFF_LINES + 10)]
    lines[fd._MAX_DIFF_LINES - 5] = f"auth_a = '{fake_secret}'\n"
    lines[fd._MAX_DIFF_LINES + 2] = f"auth_b = '{fake_secret}'\n"
    prev = _dummy_code([{"path": "cfg.py", "operation": "create", "content": ""}], version="1")
    curr = _dummy_code(
        [{"path": "cfg.py", "operation": "create", "content": "".join(lines)}],
        version="2",
    )
    first = fd._diff_pair(prev, curr)
    second = fd._diff_pair(prev, curr)
    assert first["diff"].endswith("\n[truncated diff]")
    assert secret_prefix not in first["diff"]
    assert secret_prefix not in second["diff"]
    assert "[REDACTED]" in first["diff"]
    assert len(fd._DIFF_CACHE) == 1
    cached = next(iter(fd._DIFF_CACHE.values()))
    assert secret_prefix not in cached["diff"]
