"""Transition a workflow run into the terminal BLOCKED state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from asf.agents._shared.security import redact_text
from asf.common.constants.errors import BlockedReason
from asf.contracts.models import PlatformError
from asf.orchestrator.execution import WorkflowExecution
from asf.orchestrator.run_report import attach_terminal_report
from asf.orchestrator.state_transitions import transition
from asf.state_machine import StageKind, Trigger, kind_of

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator

ErrorCategory = Literal["VALIDATION", "AGENT", "WORKFLOW", "APPROVAL", "INTEGRATION"]


@dataclass(frozen=True)
class BlockDetails:
    """Structured cause and error metadata for a BLOCKED transition."""

    reason: BlockedReason | str
    code: str
    message: str
    category: ErrorCategory = "WORKFLOW"


def block_run(
    engine: Orchestrator,
    run: WorkflowExecution,
    details: BlockDetails,
) -> None:
    """Move ``run`` to ``BLOCKED`` with a structured ``blocked_reason``."""
    safe_message = redact_text(details.message)
    run.blocked_reason = str(details.reason)
    run.errors.append(
        PlatformError(
            code=details.code,
            message=safe_message,
            category=details.category,
            retryable=False,
            timestamp=engine._now(),
        )
    )
    transition(engine._graph, run, Trigger.BLOCK)
    engine._event(
        run,
        "WORKFLOW_BLOCKED",
        safe_message,
        metadata={"blockedReason": run.blocked_reason, "code": details.code},
    )
    attach_terminal_report(engine._graph, engine._definition, run, engine._now())


def block_run_by_id(
    engine: Orchestrator,
    run_id: str,
    details: BlockDetails,
) -> WorkflowExecution:
    """Persist a ``BLOCKED`` transition for a non-terminal run."""
    with engine._edit(run_id) as run:
        kind = kind_of(engine._graph, run.state.stage)
        if kind in (
            StageKind.COMPLETED,
            StageKind.FAILED,
            StageKind.CANCELLED,
            StageKind.BLOCKED,
        ):
            return engine.get(run_id)
        run.in_flight = None
        block_run(engine, run, details)
    return engine.get(run_id)


def fail_or_block_budget(
    engine: Orchestrator,
    run: WorkflowExecution,
    exceeded_message: str,
) -> None:
    """Block the run with BUDGET_EXHAUSTED when RunBudget is exceeded."""
    block_run(
        engine,
        run,
        BlockDetails(
            reason=BlockedReason.BUDGET_EXHAUSTED,
            code="RUN_BUDGET_EXCEEDED",
            message=exceeded_message,
            category="WORKFLOW",
        ),
    )
