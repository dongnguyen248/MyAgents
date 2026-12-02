"""Platform-side model usage accounting, atomic call-boundary budgets, and step deadlines.

Token estimation uses a conservative character heuristic (``CHARS_PER_TOKEN_ESTIMATE``
plus per-message overhead and serialized tool schemas) rather than provider-exact
tokenization. When a provider fails without reporting usage, the reserved prompt
estimate is retained conservatively so failures cannot replenish the token budget.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from asf.contracts.models import ModelRequest, ModelResponse
from asf.models.errors import ModelGatewayError
from asf.models.ports import ModelGateway

__all__ = [
    "CallBudgetGuard",
    "CountingGateway",
    "ModelCallTracker",
    "RunBudgetExceededError",
    "track_model_calls",
]

_CHARS_PER_TOKEN_ESTIMATE = 4
_MESSAGE_OVERHEAD_TOKENS = 4


class RunBudgetExceededError(Exception):
    """Raised at the model-call boundary when the run budget cannot admit the call."""

    code = "RUN_BUDGET_EXCEEDED"
    category = "WORKFLOW"
    retryable = False

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = dict(details or {"errorClass": "BUDGET_EXHAUSTED"})

    def to_platform_error(self, now: datetime) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "category": self.category,
            "details": dict(self.details),
            "retryable": self.retryable,
            "timestamp": now,
        }


def estimate_prompt_tokens(request: ModelRequest) -> int:
    """Conservative token estimate for outgoing messages and tool schemas."""
    chars = sum(len(message.content) for message in request.messages)
    tools = request.parameters.get("tools")
    if tools is not None:
        chars += len(json.dumps(tools, default=str))
    msg_overhead = len(request.messages) * _MESSAGE_OVERHEAD_TOKENS
    return max(
        1, (chars + _CHARS_PER_TOKEN_ESTIMATE - 1) // _CHARS_PER_TOKEN_ESTIMATE + msg_overhead
    )


@dataclass(frozen=True)
class _Reservation:
    est_prompt: int
    completion_reserve: int


@dataclass(frozen=True)
class CallBudgetGuard:
    """Remaining run budget enforced atomically at the model-call boundary."""

    used_calls: int = 0
    max_calls: int | None = None
    used_prompt_tokens: int = 0
    max_prompt_tokens: int | None = None
    used_completion_tokens: int = 0
    max_completion_tokens: int | None = None

    def reserve(
        self, tracker: ModelCallTracker, request: ModelRequest
    ) -> tuple[ModelRequest, _Reservation | None, str | None]:
        """Atomically check and reserve call/token allowance; caller must hold tracker._lock."""
        est_prompt = estimate_prompt_tokens(request)
        err = self._check_calls_and_prompt(tracker, est_prompt)
        if err is not None:
            return request, None, err
        outgoing, comp_reserve, comp_err = self._reserve_completion(tracker, request)
        if comp_err is not None:
            return request, None, comp_err
        tracker.reserved_calls += 1
        tracker.reserved_prompt_tokens += est_prompt
        tracker.reserved_completion_tokens += comp_reserve
        return outgoing, _Reservation(est_prompt, comp_reserve), None

    def _check_calls_and_prompt(self, tracker: ModelCallTracker, est_prompt: int) -> str | None:
        total_calls = self.used_calls + tracker.calls + tracker.reserved_calls
        if self.max_calls is not None and total_calls >= self.max_calls:
            return (
                f"Run budget exceeded: model calls used/reserved {total_calls}, "
                f"limit is {self.max_calls}."
            )
        if self.max_prompt_tokens is None:
            return None
        used_p = self.used_prompt_tokens + tracker.prompt_tokens + tracker.reserved_prompt_tokens
        if used_p >= self.max_prompt_tokens or used_p + est_prompt > self.max_prompt_tokens:
            return (
                f"Run budget exceeded: prompt tokens used/reserved {used_p} + "
                f"estimated {est_prompt} exceeds limit {self.max_prompt_tokens}."
            )
        return None

    def _reserve_completion(
        self, tracker: ModelCallTracker, request: ModelRequest
    ) -> tuple[ModelRequest, int, str | None]:
        if self.max_completion_tokens is None:
            return request, 0, None
        used = (
            self.used_completion_tokens
            + tracker.completion_tokens
            + tracker.reserved_completion_tokens
        )
        remaining = self.max_completion_tokens - used
        if remaining <= 0:
            return (
                request,
                0,
                (
                    f"Run budget exceeded: completion tokens used/reserved {used}, "
                    f"limit is {self.max_completion_tokens}."
                ),
            )
        params = dict(request.parameters)
        current_cap = _opt_int(params.get("max_tokens"))
        capped = min(current_cap, remaining) if current_cap and current_cap > 0 else remaining
        params["max_tokens"] = capped
        return request.model_copy(update={"parameters": params}), capped, None


def budget_guard_from_metadata(metadata: Mapping[str, Any]) -> CallBudgetGuard | None:
    """Build a CallBudgetGuard from request.metadata['runBudget'], if present."""
    raw = metadata.get("runBudget")
    if not isinstance(raw, Mapping):
        return None
    return CallBudgetGuard(
        used_calls=_opt_int(raw.get("usedCalls")) or 0,
        max_calls=_opt_int(raw.get("maxCalls")),
        used_prompt_tokens=_opt_int(raw.get("usedPromptTokens")) or 0,
        max_prompt_tokens=_opt_int(raw.get("maxPromptTokens")),
        used_completion_tokens=_opt_int(raw.get("usedCompletionTokens")) or 0,
        max_completion_tokens=_opt_int(raw.get("maxCompletionTokens")),
    )


def _opt_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


@dataclass
class ModelCallTracker:
    """Usage accumulated for one agent execution, guarded by _lock."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_prompt_tokens: int = 0
    unknown_usage_calls: int = 0
    reserved_calls: int = 0
    reserved_prompt_tokens: int = 0
    reserved_completion_tokens: int = 0
    budget: CallBudgetGuard | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _deadline_seconds: float | None = field(default=None, repr=False)
    _started_at: datetime | None = field(default=None, repr=False)
    _clock: Callable[[], datetime] | None = field(default=None, repr=False)

    def remaining_seconds(self) -> float | None:
        if self._deadline_seconds is None or self._started_at is None or self._clock is None:
            return None
        elapsed = (self._clock() - self._started_at).total_seconds()
        return self._deadline_seconds - elapsed


_current: ContextVar[ModelCallTracker | None] = ContextVar(
    "asf_model_call_tracker",
    default=None,
)


@contextmanager
def track_model_calls(
    *,
    timeout_seconds: float | None,
    clock: Callable[[], datetime],
    started_at: datetime | None = None,
    budget: CallBudgetGuard | None = None,
) -> Iterator[ModelCallTracker]:
    """Opens the usage tracker for one agent execution."""
    tracker = ModelCallTracker(
        budget=budget,
        _deadline_seconds=timeout_seconds,
        _started_at=(
            started_at
            if started_at is not None
            else (clock() if timeout_seconds is not None else None)
        ),
        _clock=clock if timeout_seconds is not None else None,
    )
    token = _current.set(tracker)
    try:
        yield tracker
    finally:
        _current.reset(token)


@dataclass(frozen=True)
class _CallOutcome:
    prompt_tokens: int | None
    completion_tokens: int | None
    est_prompt: int
    reservation: _Reservation | None


class CountingGateway:
    """ModelGateway wrapper: atomically reserves budgets, counts usage, injects deadlines."""

    def __init__(self, inner: ModelGateway) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self.total_calls = 0
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0

    def complete(self, request: ModelRequest) -> ModelResponse:
        tracker = _current.get()
        outgoing = _with_deadline(request, tracker)
        est_prompt = estimate_prompt_tokens(outgoing)
        outgoing, reservation = self._reserve_budget(tracker, outgoing)
        try:
            response = self._inner.complete(outgoing)
        except ModelGatewayError as exc:
            prompt_t, completion_t = _usage_from_error(exc)
            outcome = _CallOutcome(prompt_t, completion_t, est_prompt, reservation)
            self._reconcile(tracker, outcome)
            raise
        except Exception:
            self._reconcile(tracker, _CallOutcome(None, None, est_prompt, reservation))
            raise
        outcome = _CallOutcome(
            response.usage.prompt_tokens,
            response.usage.completion_tokens,
            est_prompt,
            reservation,
        )
        self._reconcile(tracker, outcome)
        return response

    def _reserve_budget(
        self, tracker: ModelCallTracker | None, outgoing: ModelRequest
    ) -> tuple[ModelRequest, _Reservation | None]:
        if tracker is None or tracker.budget is None:
            return outgoing, None
        with tracker._lock:
            outgoing, reservation, exceeded = tracker.budget.reserve(tracker, outgoing)
            if exceeded is not None:
                raise RunBudgetExceededError(exceeded)
        return outgoing, reservation

    def _reconcile(self, tracker: ModelCallTracker | None, outcome: _CallOutcome) -> None:
        eff_prompt = (
            outcome.prompt_tokens if outcome.prompt_tokens is not None else outcome.est_prompt
        )
        comp_reserve = outcome.reservation.completion_reserve if outcome.reservation else 0
        eff_completion = (
            outcome.completion_tokens if outcome.completion_tokens is not None else comp_reserve
        )
        partial_or_unknown = outcome.prompt_tokens is None or outcome.completion_tokens is None
        with self._lock:
            self.total_calls += 1
            self.total_prompt_tokens += eff_prompt
            self.total_completion_tokens += eff_completion
        if tracker is not None:
            with tracker._lock:
                if outcome.reservation is not None:
                    tracker.reserved_calls = max(0, tracker.reserved_calls - 1)
                    tracker.reserved_prompt_tokens = max(
                        0, tracker.reserved_prompt_tokens - outcome.reservation.est_prompt
                    )
                    tracker.reserved_completion_tokens = max(
                        0, tracker.reserved_completion_tokens - comp_reserve
                    )
                tracker.calls += 1
                tracker.prompt_tokens += eff_prompt
                tracker.completion_tokens += eff_completion
                tracker.estimated_prompt_tokens += outcome.est_prompt
                if partial_or_unknown:
                    tracker.unknown_usage_calls += 1


def _with_deadline(request: ModelRequest, tracker: ModelCallTracker | None) -> ModelRequest:
    metadata = {k: v for k, v in request.metadata.items() if k != "runBudget"}
    if tracker is not None:
        remaining = tracker.remaining_seconds()
        if remaining is not None:
            metadata["deadlineSeconds"] = max(remaining, 0.05)
    if metadata == request.metadata:
        return request
    return request.model_copy(update={"metadata": metadata})


def _usage_from_error(exc: ModelGatewayError) -> tuple[int | None, int | None]:
    usage = exc.details.get("usage") if isinstance(exc.details, Mapping) else None
    if not isinstance(usage, Mapping):
        return None, None
    prompt = _opt_int(usage.get("prompt_tokens"))
    completion = _opt_int(usage.get("completion_tokens"))
    return (
        max(0, prompt) if prompt is not None else None,
        max(0, completion) if completion is not None else None,
    )
