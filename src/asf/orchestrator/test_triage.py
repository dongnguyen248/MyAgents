"""Pre-fix test failure triage (ENV_ISSUE, TEST_ISSUE/flaky, SPEC_OR_PLAN_ISSUE, CODE_BUG)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from asf.contracts.models import Artifact
from asf.orchestrator.code_loop import CodeLoopPolicy
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.fix_budget import consecutive_stalled_count

__all__ = [
    "TRIAGE_CODE_BUG",
    "TRIAGE_ENV_ISSUE",
    "TRIAGE_SPEC_OR_PLAN_ISSUE",
    "TRIAGE_TEST_ISSUE",
    "TriageDecision",
    "triage_test_failure",
]

TRIAGE_ENV_ISSUE = "ENV_ISSUE"
TRIAGE_TEST_ISSUE = "TEST_ISSUE"
TRIAGE_SPEC_OR_PLAN_ISSUE = "SPEC_OR_PLAN_ISSUE"
TRIAGE_CODE_BUG = "CODE_BUG"

_FLAKY_RE = re.compile(
    r"\b(?:timed?\s*out|flaky|race\s+condition|econnreset|etimedout|deadlock|"
    r"address\s+already\s+in\s+use|order[- ]dependent|intermittent)\b",
    re.I,
)
_SPEC_CONFLICT_RE = re.compile(
    r"\b(?:contradicts?\s+spec|ambiguous\s+spec|missing\s+requirement|"
    r"spec\s+conflict|plan\s+conflict)\b",
    re.I,
)

LlmTriageFn = Callable[[WorkflowExecution, Artifact | None], tuple[str, str] | None]


@dataclass(frozen=True)
class TriageDecision:
    triage_class: str
    reason: str
    should_retest_flaky: bool = False
    should_escalate: bool = False


def _report_text(report: Artifact | None) -> str:
    if report is None or not isinstance(report.content, Mapping):
        return ""
    rep = report.content.get("report")
    if not isinstance(rep, Mapping):
        return ""
    parts = [str(rep.get("summary") or "")]
    for cmd in rep.get("commands") or []:
        if isinstance(cmd, Mapping):
            parts.append(str(cmd.get("stdout") or ""))
            parts.append(str(cmd.get("stderr") or ""))
    return "\n".join(parts)


def _should_run_llm_triage(run: WorkflowExecution, policy: CodeLoopPolicy) -> bool:
    if policy.triage_llm_enabled:
        return True
    if not policy.triage_llm_on_first_stall:
        return False
    attempts = run.context.get("_fixAttempts")
    if not isinstance(attempts, list) or not attempts:
        return False
    return consecutive_stalled_count(attempts) == 1 and not run.context.get("_stallTriageRan")


def _llm_spec_triage(
    run: WorkflowExecution,
    report: Artifact | None,
    policy: CodeLoopPolicy,
    llm_classifier: LlmTriageFn | None,
) -> TriageDecision | None:
    if llm_classifier is None or not _should_run_llm_triage(run, policy):
        return None
    run.context["_stallTriageRan"] = True
    verdict = llm_classifier(run, report)
    if verdict is None or verdict[0] != TRIAGE_SPEC_OR_PLAN_ISSUE:
        return None
    return TriageDecision(
        triage_class=TRIAGE_SPEC_OR_PLAN_ISSUE,
        reason=verdict[1] or "LLM triage classified failure as SPEC/PLAN issue.",
        should_escalate=True,
    )


def triage_test_failure(
    run: WorkflowExecution,
    report: Artifact | None,
    policy: CodeLoopPolicy,
    *,
    llm_classifier: LlmTriageFn | None = None,
) -> TriageDecision:
    """Classify a test failure before dispatching FixAgent."""
    text = _report_text(report)
    used_reruns = int(run.context.get("_flakyRerunsUsed") or 0)
    if _FLAKY_RE.search(text) and used_reruns < policy.flaky_retest_count:
        return TriageDecision(
            TRIAGE_TEST_ISSUE,
            "Suspected flaky/timing test failure; rerunning once to confirm.",
            should_retest_flaky=True,
        )
    if _SPEC_CONFLICT_RE.search(text):
        return TriageDecision(
            TRIAGE_SPEC_OR_PLAN_ISSUE,
            "Test failure indicates a SPEC/PLAN requirement conflict.",
            should_escalate=True,
        )
    if llm_decision := _llm_spec_triage(run, report, policy, llm_classifier):
        return llm_decision
    return TriageDecision(TRIAGE_CODE_BUG, "Classified as code bug for FixAgent.")
