"""Per-run model budget: the orchestrator's cost ceiling."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import Field

from asf.configuration.platform import ConfigModel
from asf.contracts.models import AgentResult
from asf.orchestrator.execution import WorkflowExecution

__all__ = ["RunBudget", "budget_exceeded_message", "run_budget_metadata"]


class RunBudget(ConfigModel):
    max_prompt_tokens: int | None = Field(default=None, ge=1)
    max_completion_tokens: int | None = Field(default=None, ge=1)
    max_model_calls: int | None = Field(default=None, ge=1)


def budget_exceeded_message(
    run: WorkflowExecution,
    budget: RunBudget,
) -> str | None:
    """Why this run is over or at its budget limit, or None when calls can still be admitted."""
    prompt = sum(result.metrics.prompt_tokens for result in run.results)
    completion = sum(result.metrics.completion_tokens for result in run.results)
    calls = sum(result.metrics.model_calls for result in run.results)
    checks = (
        ("prompt tokens", prompt, budget.max_prompt_tokens),
        ("completion tokens", completion, budget.max_completion_tokens),
        ("model calls", calls, budget.max_model_calls),
    )
    for label, used, limit in checks:
        if limit is not None and used >= limit:
            return (
                f"Run budget exceeded: {label} used {used},"
                f" limit is {limit}. The run was stopped before"
                " dispatching another step; raise the budget in the"
                " platform configuration to let runs spend more."
            )
    return None


def run_budget_metadata(
    budget: RunBudget | None,
    results: Sequence[AgentResult],
) -> dict[str, Any] | None:
    """Serialize remaining run budget and prior usage for call-boundary admission."""
    if budget is None:
        return None
    return {
        "usedCalls": sum(r.metrics.model_calls for r in results),
        "maxCalls": budget.max_model_calls,
        "usedPromptTokens": sum(r.metrics.prompt_tokens for r in results),
        "maxPromptTokens": budget.max_prompt_tokens,
        "usedCompletionTokens": sum(r.metrics.completion_tokens for r in results),
        "maxCompletionTokens": budget.max_completion_tokens,
    }
