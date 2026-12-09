"""Applying AI review results (Phase 12).

The apply half of the AI review loop, split from ``ai_review`` for
size: :class:`AiReviewApply` runs inside the tick's commit phase,
after the claim token has been re-validated. It persists the review
artifact, re-derives the verdict in code from the findings, and
records the decision as reviewer ``ai-reviewer`` through the
ApprovalService — so revision counting, producer feedback and
escalation keep flowing through the state machine exactly as they
do for a human decider. A decision that landed while the reviewer
ran (a human override) wins: the apply stands down and lets the
normal approval sync consume it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from asf.agents._shared.security import redact_text
from asf.agents.artifact_review.prompts import ArtifactReviewContent
from asf.agents.artifact_review.render import render_feedback
from asf.agents.artifact_review.verdict import (
    RoundOutcome,
    artifact_hash,
    derive_verdict,
    detect_regression,
    detect_stagnation,
)
from asf.approval.mode import ResolvedApproval
from asf.approval.models import AI_REVIEWER
from asf.common.constants.errors import BlockedReason
from asf.contracts.models import AgentResult, PlatformError
from asf.orchestrator.ai_review import (
    MAX_REVIEW_ATTEMPTS,
    REVIEW_ARTIFACT_TYPE,
    REVIEW_RETRY_DELAY_SECONDS,
    AiReviewStage,
    Escalation,
    _review_content,
    ai_stage,
)
from asf.orchestrator.blocked import BlockDetails, block_run
from asf.orchestrator.execution import Observation, WorkflowExecution
from asf.workflow.definition import WorkflowStepDef

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator

__all__ = ["AiReviewApply", "RoundState", "apply_review_result"]


@dataclass(frozen=True)
class RoundState:
    """What the stagnation decision reads: the gate, the round, the history."""

    resolved: ResolvedApproval
    content: ArtifactReviewContent
    previous: RoundOutcome
    current: RoundOutcome
    feedback: str


_UNREADABLE_RESULT_COMMENT = "AI reviewer returned an unreadable result; escalating to a human."

_FALLBACK_ERROR_CODES = frozenset(
    {
        "LLM_TIMEOUT",
        "INTEGRATION_UNAVAILABLE",
        "LLM_INVALID_RESPONSE",
        "REVIEWER_SCHEMA_EXHAUSTED",
    }
)

#: Cap for the reviewer error message carried on the escalation
#: event: long enough to name the fix, short enough for a panel.
_ERROR_MESSAGE_LIMIT = 240


def _short_error_message(error: PlatformError) -> str:
    """The error's message made safe and short for the escalation
    event: redacted first, so a secret the cap would cut in half
    cannot survive in truncated form."""
    return redact_text(error.message)[:_ERROR_MESSAGE_LIMIT]


def _provider_message(error: PlatformError) -> str | None:
    """The provider's own message from the error's details, when the
    gateway recorded one — already redacted and capped at its source
    (the gateway's providerMessage detail), so it is copied as-is."""
    raw = error.details.get("providerMessage")
    return raw if isinstance(raw, str) and raw else None


def apply_review_result(
    engine: Orchestrator, run: WorkflowExecution, result: AgentResult | None
) -> None:
    """Apply a claimed dispatch's review result, if it produced one."""
    if result is not None:
        AiReviewApply(engine).apply(run, result)


class AiReviewApply:
    """Commit-phase applier for one engine's AI review results."""

    def __init__(self, engine: Orchestrator) -> None:
        self._engine = engine
        self._stage: AiReviewStage = ai_stage(engine)

    def apply(self, run: WorkflowExecution, result: AgentResult) -> None:
        """Apply one reviewer result inside the tick's commit phase."""
        engine = self._engine
        step = engine._step(run)
        self._record_result(run, result)
        if result.status != "SUCCESS" or result.errors:
            if not self._superseded(run):
                self._apply_failure(run, step, result)
            return
        content = self._result_content(result)
        if content is None:
            self._escalate_unreadable(run, step)
            return
        resolved = self._stage.resolved(run, step)
        verdict = derive_verdict(
            list(content.findings),
            resolved.block_on,
            round_number=self._stage._round_number(run, step),
        )
        engine._publish_artifacts(run, result)
        self._event_completed(run, step, content, verdict)
        if self._superseded(run):
            return
        if verdict == "APPROVE":
            self._stage._decide(run, "APPROVED", _approval_comment(content))
            engine._sync_approval(run)
            return
        self._apply_changes_requested(run, step, resolved, content)

    def _record_result(self, run: WorkflowExecution, result: AgentResult) -> None:
        run.results.append(result.model_copy(deep=True))
        for event in result.events:
            run.observations.append(Observation(id=event.id, event=event.model_copy(deep=True)))
        run.observations.append(
            Observation(id=result.request_id + ":metrics", result=result.model_copy(deep=True))
        )

    def _result_content(self, result: AgentResult) -> ArtifactReviewContent | None:
        artifact = next(
            (item for item in result.artifacts if item.type == REVIEW_ARTIFACT_TYPE), None
        )
        if artifact is None:
            return None
        return _review_content(artifact)

    def _event_completed(
        self,
        run: WorkflowExecution,
        step: WorkflowStepDef,
        content: ArtifactReviewContent,
        verdict: str,
    ) -> None:
        self._engine._event(
            run,
            "AI_REVIEW_COMPLETED",
            f"AI review of {step.name} completed (round {self._stage._round_number(run, step)})",
            metadata={
                "stepId": step.id,
                "stage": step.stage.lower(),
                "round": self._stage._round_number(run, step),
                "verdict": verdict,
                "counts": _severity_counts(content),
            },
        )

    def _superseded(self, run: WorkflowExecution) -> bool:
        """True when a decision landed while the reviewer ran: apply
        that decision through the normal sync and stand down."""
        engine = self._engine
        if run.approval_id is None:
            return True
        service, _ = engine._approval_dependencies()
        if service.get(run.approval_id).status == "PENDING":
            return False
        engine._sync_approval(run)
        return True

    def _escalate_unreadable(self, run: WorkflowExecution, step: WorkflowStepDef) -> None:
        self._fallback_to_human(run, step, "REVIEWER_SCHEMA_EXHAUSTED", _UNREADABLE_RESULT_COMMENT)

    def _block_no_approval(self, run: WorkflowExecution, code: str, detail: str) -> None:
        block_run(
            self._engine,
            run,
            BlockDetails(
                reason=BlockedReason.REVIEWER_SCHEMA_EXHAUSTED,
                code=code,
                message=redact_text(detail)[:_ERROR_MESSAGE_LIMIT],
                category="AGENT",
            ),
        )

    def _fallback_to_human(
        self, run: WorkflowExecution, step: WorkflowStepDef, code: str, detail: str
    ) -> None:
        if run.approval_id is None:
            self._block_no_approval(run, code, detail)
            return
        now = self._engine._now()
        reason_text = redact_text(detail)[:_ERROR_MESSAGE_LIMIT]
        comment = {
            "author": AI_REVIEWER,
            "at": now.isoformat(),
            "text": f"AI review fallback to human ({code} at {now.isoformat()}): {reason_text}",
        }
        service, _ = self._engine._approval_dependencies()
        service.append_comment(
            run.approval_id,
            comment,
            metadata_updates={
                "aiReviewFallback": {"code": code, "at": now.isoformat(), "reason": reason_text}
            },
        )
        run.retry_at = None
        self._engine._event(
            run,
            "AI_REVIEW_FALLBACK_TO_HUMAN",
            f"AI review of {step.name} fell back to human approval ({code})",
            metadata={"stepId": step.id, "stage": step.stage.lower(), "code": code},
        )

    def _apply_failure(
        self, run: WorkflowExecution, step: WorkflowStepDef, result: AgentResult
    ) -> None:
        first = result.errors[0] if result.errors else None
        if first is not None and first.code in _FALLBACK_ERROR_CODES:
            self._fallback_to_human(run, step, first.code, first.message)
            return
        summary = "; ".join(
            f"{error.code}: {redact_text(error.message)}" for error in result.errors
        )
        immediate = _immediate_block_details(first, summary)
        if immediate is not None:
            block_run(self._engine, run, immediate)
            return
        key = f"ai-review:{run.approval_id}"
        attempts = run.attempts.get(key, 0) + 1
        run.attempts[key] = attempts
        if attempts < MAX_REVIEW_ATTEMPTS:
            run.retry_at = self._engine._now() + timedelta(seconds=REVIEW_RETRY_DELAY_SECONDS)
            return
        block_run(self._engine, run, _provider_failure_details(attempts, summary, first))

    def _apply_changes_requested(
        self,
        run: WorkflowExecution,
        step: WorkflowStepDef,
        resolved: ResolvedApproval,
        content: ArtifactReviewContent,
    ) -> None:
        engine = self._engine
        previous = self._previous_outcome(run, step)
        current = RoundOutcome(
            findings=tuple(content.findings),
            artifact_hash=artifact_hash(run.artifacts[step.produces[0]]),
        )
        feedback = render_feedback(list(content.findings), _regressions(previous, content))
        # Exhaustion is checked first: at the revision limit the
        # project's onExhausted choice governs, while stagnation is
        # the early stop for rounds that still have revisions left.
        if run.state.revisions.get(step.id, 0) >= self._effective_max(run, step, resolved):
            if resolved.on_exhausted == "accept_with_warnings" and not _has_open_blocker(content):
                self._accept_with_warnings(run, step, content)
            elif resolved.on_exhausted == "block":
                self._block_revisions_exhausted(run, step, feedback)
            else:
                self._stage._escalate(
                    run, step, Escalation(reason="MAX_REVISIONS", comment=feedback)
                )
            return
        if previous is not None and self._stagnated(
            run, step, RoundState(resolved, content, previous, current, feedback)
        ):
            return
        self._stage._decide(run, "REQUEST_CHANGES", feedback or content.summary)
        engine._sync_approval(run)

    def _event_stagnation(self, run: WorkflowExecution, step: WorkflowStepDef) -> None:
        """Record that the producer stopped converging, whatever happens next.

        The event is the human-facing trace of a review loop that stalled:
        with the default ``onExhausted`` the run carries on and the open
        findings are attached to the approval as warnings, so the event
        must still say why they were accepted.
        """
        self._engine._event(
            run,
            "AI_REVIEW_STAGNATION",
            f"AI review of {step.name} made no progress on the blocking findings",
            metadata={"stepId": step.id, "stage": step.stage.lower()},
        )

    def _previous_outcome(
        self, run: WorkflowExecution, step: WorkflowStepDef
    ) -> RoundOutcome | None:
        previous = self._stage._previous_review(run, step)
        if previous is None:
            return None
        content = _review_content(previous)
        if content is None:
            return None
        reviewed = next(
            (
                artifact
                for artifact in run.artifact_history.values()
                if artifact.id == previous.metadata.get("reviewedArtifactId")
                and artifact.version == previous.metadata.get("reviewedArtifactVersion")
            ),
            None,
        )
        return RoundOutcome(
            findings=tuple(content.findings),
            artifact_hash=artifact_hash(reviewed) if reviewed is not None else "",
        )

    def _effective_max(
        self, run: WorkflowExecution, step: WorkflowStepDef, resolved: ResolvedApproval
    ) -> int:
        graph_max = self._engine._graph.max_revisions.get(step.id, resolved.max_revisions)
        return min(resolved.max_revisions, graph_max)

    def _stagnated(
        self,
        run: WorkflowExecution,
        step: WorkflowStepDef,
        state: RoundState,
    ) -> bool:
        """End a round whose producer stopped converging; True when it did.

        The stall is recorded either way — the human-facing trace of a
        loop that gave up. What follows it is the project's choice: accept
        the artifact with the open findings as warnings (the default) or
        park the run for a human decision.
        """
        if not detect_stagnation(state.previous, state.current, block_on=state.resolved.block_on):
            return False
        self._event_stagnation(run, step)
        if state.resolved.on_exhausted == "accept_with_warnings" and not _has_open_blocker(
            state.content
        ):
            self._accept_with_warnings(run, step, state.content, reason="NO_PROGRESS")
        elif state.resolved.on_exhausted == "block":
            self._block_revisions_exhausted(run, step, state.feedback)
        else:
            self._stage._escalate(
                run, step, Escalation(reason="NO_PROGRESS", comment=state.feedback)
            )
        return True

    def _block_revisions_exhausted(
        self, run: WorkflowExecution, step: WorkflowStepDef, feedback: str
    ) -> None:
        block_run(
            self._engine,
            run,
            BlockDetails(
                reason=BlockedReason.REVIEW_REVISIONS_EXHAUSTED,
                code="REVIEW_REVISIONS_EXHAUSTED",
                message=feedback or f"AI review of {step.name} exhausted revisions",
                category="WORKFLOW",
            ),
        )

    def _accept_with_warnings(
        self,
        run: WorkflowExecution,
        step: WorkflowStepDef,
        content: ArtifactReviewContent,
        reason: str = "MAX_REVISIONS",
    ) -> None:
        engine = self._engine
        open_findings = render_feedback(list(content.findings), [])
        comment = (
            "AI review accepted with warnings "
            f"(onExhausted: accept_with_warnings, reason: {reason})."
        )
        if open_findings:
            comment += "\nStill open:\n" + open_findings
        self._stage._decide(run, "APPROVED", comment)
        engine._event(
            run,
            "AI_REVIEW_ACCEPTED_WITH_WARNINGS",
            f"AI review of {step.name} accepted with warnings ({reason})",
            metadata={"stepId": step.id, "stage": step.stage.lower(), "reason": reason},
        )
        engine._sync_approval(run)


def _regressions(previous: RoundOutcome | None, content: ArtifactReviewContent) -> list[str]:
    if previous is None:
        return []
    return detect_regression(list(previous.findings), list(content.findings))


def _immediate_block_details(first: PlatformError | None, summary: str) -> BlockDetails | None:
    if first is None:
        return None
    if first.code == "RUN_BUDGET_EXCEEDED":
        return BlockDetails(
            reason=BlockedReason.BUDGET_EXHAUSTED,
            code=first.code,
            message=summary or "Run budget exceeded during AI review",
            category="WORKFLOW",
        )
    if first.code == "LLM_INVALID_RESPONSE":
        return BlockDetails(
            reason=BlockedReason.REVIEWER_SCHEMA_EXHAUSTED,
            code=first.code,
            message=summary or "AI reviewer schema repair exhausted",
            category="AGENT",
        )
    return None


def _provider_failure_details(
    attempts: int, summary: str, first: PlatformError | None
) -> BlockDetails:
    return BlockDetails(
        reason=BlockedReason.PROVIDER_UNAVAILABLE,
        code=first.code if first is not None else "INTEGRATION_UNAVAILABLE",
        message=f"AI reviewer failed after {attempts} attempts: {summary or 'unknown error'}",
        category="INTEGRATION",
    )


def _severity_counts(content: ArtifactReviewContent) -> dict[str, int]:
    counts = {"BLOCKER": 0, "MAJOR": 0, "MINOR": 0, "NIT": 0}
    for finding in content.findings:
        counts[finding.severity] += 1
    return counts


def _approval_comment(content: ArtifactReviewContent) -> str:
    comment = content.summary
    non_blocking = render_feedback(list(content.findings), [])
    if non_blocking:
        comment += "\nNon-blocking findings:\n" + non_blocking
    return comment


def _has_open_blocker(content: ArtifactReviewContent) -> bool:
    return any(
        f.severity == "BLOCKER" and f.status in ("NEW", "STILL_OPEN") for f in content.findings
    )
