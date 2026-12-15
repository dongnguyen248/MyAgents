"""Routing of review/test verdicts inside the code loop.

Kept beside the engine (the ``ai_review_apply`` pattern) so
``Orchestrator._apply_result`` stays small: the engine validates the
artifact shape, then hands a code-loop review/test result here.
Verdicts route exactly as they always have — the expected verdict
completes (or advances to the next task item), anything else asks
for a fix — with one addition: a test report of NO_TESTS (pytest
ran and collected nothing) is not a failure code can fix, so the
run escalates to the operator at TEST_ESCALATED instead of
spending fix budget. No Fix dispatch, no revision spent. If the
operator has recorded a run-scoped skip for this run, that
recorded decision is applied to the item instead of parking
again (see ``asf.orchestrator.test_ops``).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from asf.agents._shared.security import redact_text
from asf.agents.test.agent import PYTEST_NO_TESTS_EXIT_CODE
from asf.common.constants.errors import BlockedReason
from asf.contracts.models import AgentResult
from asf.orchestrator.ci_push_state import maybe_run_post_test_integration
from asf.orchestrator.code_loop import CodeLoopPolicy
from asf.orchestrator.env_failure import classify_test_env_failure_details
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_budget import evaluate_test_failure
from asf.orchestrator.fix_diagnostics import (
    escalate_no_progress,
    is_unrelated_collection_loop,
)
from asf.orchestrator.test_ops import apply_skip_decision, run_scoped_skip
from asf.orchestrator.test_triage import (
    TRIAGE_SPEC_OR_PLAN_ISSUE,
    TRIAGE_TEST_ISSUE,
    triage_test_failure,
)
from asf.state_machine.machine import apply
from asf.state_machine.triggers import Trigger
from asf.workflow.definition import WorkflowStepDef

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator

logger = logging.getLogger(__name__)

_ALLOWED_VERDICTS = {
    "review": ("APPROVE", "CHANGES_REQUESTED"),
    "test": ("PASS", "FAIL", "NO_TESTS", "TIMEOUT"),
}
_EXPECTED_VERDICTS = {"review": "APPROVE", "test": "PASS"}


def apply_quality_result(
    engine: Orchestrator,
    run: WorkflowExecution,
    step: WorkflowStepDef,
    result: AgentResult,
) -> None:
    """Validate and route one code-loop review/test result."""
    verdict = result.output.get("verdict") if isinstance(result.output, dict) else None
    if verdict not in _ALLOWED_VERDICTS[step.agent_type or ""]:
        engine._fail(run, "VALIDATION_FAILED", "Invalid quality verdict", "VALIDATION")
        return
    if not engine._linked_output(run, step, result):
        return
    engine._publish_artifacts(run, result)
    run.retry_attempts = 0
    _route_verdict(engine, run, step, result)


def _route_verdict(
    engine: Orchestrator,
    run: WorkflowExecution,
    step: WorkflowStepDef,
    result: AgentResult,
) -> None:
    verdict = result.output.get("verdict") if isinstance(result.output, dict) else None
    if verdict == "NO_TESTS":
        _handle_no_tests(engine, run, result)
        return
    if verdict == "TIMEOUT":
        _handle_test_timeout(engine, run, result)
        return
    if verdict != _EXPECTED_VERDICTS[step.agent_type or ""]:
        if step.agent_type == "test":
            _route_test_failure(engine, run)
        else:
            engine._request_fix(run)
        return
    if step.agent_type == "test":
        _complete_test_pass(engine, run)
        return
    _advance_complete_or_integrate(engine, run)


def _advance_complete_or_integrate(engine: Orchestrator, run: WorkflowExecution) -> None:
    next_state = apply(engine._graph, run.state, Trigger.COMPLETE)
    if not maybe_run_post_test_integration(engine, run, next_state, skipped=False):
        return
    run.state = next_state


def _complete_test_pass(engine: Orchestrator, run: WorkflowExecution) -> None:
    if run.context.pop("_pendingFlakyCheck", None):
        _escalate_flaky_confirmed(engine, run)
        return
    if run.context.pop("_pendingFullTests", None):
        _advance_complete_or_integrate(engine, run)
        return
    if engine._next_item(run):
        return
    if _has_full_stage_commands(run):
        run.context["_pendingFullTests"] = True
        return
    _advance_complete_or_integrate(engine, run)


def _escalate_flaky_confirmed(engine: Orchestrator, run: WorkflowExecution) -> None:
    from asf.orchestrator.handoff_report import record_handoff_report

    msg = "Flaky test confirmed (passed on rerun without code change) — waiting for operator"
    run.context["_lastTriageClass"] = TRIAGE_TEST_ISSUE
    run.state = apply(engine._graph, run.state, Trigger.ESCALATE)
    record_handoff_report(run, msg)
    engine._event(
        run,
        "WORKFLOW_ESCALATED",
        msg,
        metadata={
            "reason": TRIAGE_TEST_ISSUE,
            "suggestedActions": ["skip_tests", "retest", "cancel"],
        },
    )


def _has_full_stage_commands(run: WorkflowExecution) -> bool:
    report_art = run.artifacts.get("TEST_REPORT")
    report = (
        report_art.content.get("report")
        if report_art and isinstance(report_art.content, dict)
        else None
    )
    reasons = report.get("selectionReasons") if isinstance(report, dict) else None
    if isinstance(reasons, list) and "all-changes-matched-command-paths" in reasons:
        return False
    project = run.context.get("project")
    commands = project.get("testCommands") if isinstance(project, dict) else None
    if not isinstance(commands, list):
        return False
    return any(isinstance(entry, dict) and entry.get("stage") == "full" for entry in commands)


def _env_escalation_metadata(summary: Any) -> dict[str, Any]:
    metadata: dict[str, Any] = {"reason": BlockedReason.ENV_FAILURE.value}
    if summary is not None:
        metadata["missingModules"] = list(summary.missing_modules)
        metadata["interpreter"] = summary.interpreter
        metadata["interpreterSource"] = summary.interpreter_source
        metadata["suggestedActions"] = ["retest", "replace_test_commands", "cancel"]
    return metadata


def _escalate_spec_or_plan(engine: Orchestrator, run: WorkflowExecution, reason: str) -> None:
    from asf.orchestrator.handoff_report import record_handoff_report

    safe_reason = redact_text(reason)
    run.state = apply(engine._graph, run.state, Trigger.ESCALATE)
    record_handoff_report(run, safe_reason)
    engine._event(
        run,
        "WORKFLOW_ESCALATED",
        safe_reason,
        metadata={
            "reason": TRIAGE_SPEC_OR_PLAN_ISSUE,
            "suggestedActions": ["rewind_plan", "rewind_implement", "cancel"],
        },
    )


def _dispatch_triage(
    engine: Orchestrator,
    run: WorkflowExecution,
    report: Any,
    policy: CodeLoopPolicy,
) -> None:
    decision = triage_test_failure(run, report, policy)
    run.context["_lastTriageClass"] = decision.triage_class
    run.context["_lastTriageReason"] = decision.reason
    if decision.should_retest_flaky:
        run.context["_flakyRerunsUsed"] = int(run.context.get("_flakyRerunsUsed") or 0) + 1
        run.context["_pendingFlakyCheck"] = True
        engine._event(run, "TEST_FLAKY_RETEST", decision.reason)
        return
    if decision.should_escalate:
        _escalate_spec_or_plan(engine, run, decision.reason)
        return
    engine._request_fix(run)


def _route_test_failure(engine: Orchestrator, run: WorkflowExecution) -> None:
    run.context.pop("_pendingFullTests", None)
    run.context.pop("_pendingFlakyCheck", None)
    report = run.artifacts.get("TEST_REPORT")
    is_env, env_msg, summary = classify_test_env_failure_details(report, run.artifacts.get("CODE"))
    if is_env:
        run.context["_lastTriageClass"] = "ENV_ISSUE"
        run.state = apply(engine._graph, run.state, Trigger.ESCALATE)
        engine._event(
            run, "WORKFLOW_ESCALATED", env_msg, metadata=_env_escalation_metadata(summary)
        )
        return
    if is_unrelated_collection_loop(run, report):
        escalate_no_progress(
            engine, run, "Collection error repeated without progress — escalating (FIX_NO_PROGRESS)"
        )
        return
    policy = engine._code_loop or CodeLoopPolicy()
    if early_stop := evaluate_test_failure(engine, run, report, policy):
        from asf.orchestrator.fix_budget import escalate_fix_stalled

        escalate_fix_stalled(engine, run, early_stop)
        return
    _dispatch_triage(engine, run, report, policy)


def _handle_test_timeout(engine: Orchestrator, run: WorkflowExecution, result: AgentResult) -> None:
    """Park the run at TEST_ESCALATED on command timeout without burning fix budget."""
    output = result.output if isinstance(result.output, dict) else {}
    cmd = redact_text(str(output.get("timedOutCommand") or "the configured test command"))
    metadata: dict[str, Any] = {
        "reason": BlockedReason.TEST_TIMEOUT.value,
        "timedOutCommand": cmd,
        "suggestedActions": ["replace_test_commands", "retest", "cancel"],
    }
    for key in ("timeoutSeconds", "durationMs", "lastRunningTest"):
        if output.get(key) is not None:
            value = output[key]
            metadata[key] = redact_text(value) if isinstance(value, str) else value
    run.state = apply(engine._graph, run.state, Trigger.ESCALATE)
    engine._event(
        run,
        "WORKFLOW_ESCALATED",
        f"Test command timed out: '{cmd}' — waiting for operator",
        metadata=metadata,
    )


def _handle_no_tests(engine: Orchestrator, run: WorkflowExecution, result: AgentResult) -> None:
    """Apply the run's standing skip if one is recorded, else park.

    This branch is only reached on a NO_TESTS verdict, which the
    Test agent produces solely for a pytest-recognisable command
    that collected nothing (exit 5) — so a standing skip can never
    suppress a real test result. Without one, the run parks for a
    fresh operator decision, exactly as before.
    """
    standing = run_scoped_skip(run)
    if standing is not None:
        apply_skip_decision(engine, run, standing)
        return
    escalate_no_tests(engine, run, result)


def escalate_no_tests(engine: Orchestrator, run: WorkflowExecution, result: AgentResult) -> None:
    """Park the run for an operator decision; no fix is requested."""
    argv = _no_tests_argv(result.output)
    run.state = apply(engine._graph, run.state, Trigger.ESCALATE)
    engine._event(
        run,
        "WORKFLOW_ESCALATED",
        f"No tests were collected by '{argv}' (pytest exit 5) — waiting for operator",
        metadata={"reason": "NO_TESTS"},
    )


def _no_tests_argv(output: object) -> str:
    """The argv of the first command that collected nothing.

    The report is the agent's own output; only the argv is quoted
    (redacted like every other surfaced command line) — never the
    command's stdout/stderr.
    """
    commands = output.get("commands") if isinstance(output, dict) else None
    if not isinstance(commands, list):
        return "the configured test command"
    entry = next((item for item in commands if _collects_nothing(item)), None)
    argv = entry.get("argv") if isinstance(entry, dict) else None
    if isinstance(argv, list) and argv:
        return redact_text(" ".join(str(part) for part in argv))
    return "the configured test command"


def _collects_nothing(entry: object) -> bool:
    if not isinstance(entry, dict) or entry.get("exitCode") != PYTEST_NO_TESTS_EXIT_CODE:
        return False
    argv = entry.get("argv")
    return isinstance(argv, list) and bool(argv)
