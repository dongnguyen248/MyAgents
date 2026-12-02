from __future__ import annotations

from datetime import UTC, datetime

from asf.contracts.models import AgentResult, Artifact, RunMetrics
from asf.orchestrator.code_loop import ESCALATED_STAGE, TEST_ESCALATED_STAGE
from asf.orchestrator.fix_diagnostics import failure_signature
from tests.unit.test_fix_diagnostics import (
    _approve_review,
    _build_orchestrator,
    _code_artifact,
    _drive,
    _start_run,
    _test_artifact,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _rep(stdout: str, *, exit_code: int = 2) -> Artifact:
    return Artifact(
        id="rep-1",
        type="TEST_REPORT",
        name="test-report",
        version="1",
        created_by="agent-test",
        created_at=NOW,
        content={
            "report": {
                "verdict": "FAIL",
                "commands": [
                    {
                        "argv": ["python", "-m", "pytest", "-q"],
                        "exitCode": exit_code,
                        "stdout": stdout,
                        "stderr": "",
                    }
                ],
            }
        },
    )


def test_failure_signature_handles_quiet_summary_collection_errors() -> None:
    quiet_out = (
        "=========================== short test summary info ===========================\n"
        "ERROR tests/unit/test_alpha.py\n"
        "ERROR tests/unit/test_beta.py\n"
        "2 errors in 0.40s\n"
    )
    sig = failure_signature(_rep(quiet_out))
    assert sig is not None
    assert sig[0][0] == 2
    assert any("test_alpha.py" in item for item in sig[0][1])
    assert any("test_beta.py" in item for item in sig[0][1])


def test_failure_signature_extracts_exception_type_per_collection_file() -> None:
    verbose_out = (
        "_________________ ERROR collecting tests/unit/test_alpha.py _________________\n"
        "tests/unit/test_alpha.py:1: in <module>\n"
        "E   ImportError: cannot import name 'A'\n"
        "_________________ ERROR collecting tests/unit/test_beta.py __________________\n"
        "tests/unit/test_beta.py:3: in <module>\n"
        "E   SyntaxError: invalid syntax\n"
        "=========================== short test summary info ===========================\n"
        "ERROR tests/unit/test_alpha.py\n"
        "ERROR tests/unit/test_beta.py\n"
    )
    sig = failure_signature(_rep(verbose_out))
    assert sig is not None
    items = sig[0][1]
    assert "ERROR:tests/unit/test_alpha.py:ImportError" in items
    assert "ERROR:tests/unit/test_beta.py:SyntaxError" in items


def test_repeated_unrelated_collection_error_escalates_fix_no_progress() -> None:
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
                            "argv": ["python", "-m", "pytest", "-q"],
                            "exitCode": 2,
                            "stdout": (
                                "=== short test summary info ===\n"
                                "ERROR tests/unit/test_unrelated.py - RuntimeError: boom\n"
                            ),
                            "stderr": "",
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
                        {
                            "path": "src/app.py",
                            "operation": "create",
                            "content": f"x = {n + 1}\n",
                        }
                    ],
                    revision_of=f"code-{n}",
                    created_by="agent-fix",
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
    )
    run = _start_run(orch)
    final = _drive(orch, run.id)
    assert final.state.stage in (ESCALATED_STAGE, TEST_ESCALATED_STAGE)
    esc = [
        o.event
        for o in final.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc and esc[-1].metadata.get("reason") == "FIX_NO_PROGRESS"
    assert agents["fix"].calls == 1
