"""The live map tap: sink protocol, ambient default, gateway wrapper.

The map is display-only. A tap's ``emit`` must be O(1), non-blocking
and never raise; ``emit_safely`` additionally swallows any tap error,
so a broken or slow map can never change a model call's outcome.
When no default tap is installed (tests, library use), reporting is
a no-op.

Attribution mirrors the counting gateway's tracker: BaseAgent opens
a ``map_call_context`` around each execution, and the gateway
wrapper reads it to stamp pulses with the run, task, agent and
request ids. Ids derive from that context (the request id, a
per-execution call counter). A call's start timestamp is the later
of the wall clock and the previous call's end in the same
execution, so model pulses order correctly against each other and
against the tool wrappers' wall-clock pulses; durations come from
a monotonic counter, never from the timestamps themselves.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from threading import Lock
from time import perf_counter
from typing import Any, Protocol

from asf.contracts.map_events import MapEvent, MapStatus, clean_label
from asf.contracts.models import AgentRequest, ModelRequest, ModelResponse
from asf.models.errors import ALLOWED_GATEWAY_ERROR_CODES, ModelGatewayError
from asf.models.finish import classify_finish_reason
from asf.models.ports import ModelGateway

__all__ = [
    "MapTap",
    "MapTapGateway",
    "ModelMapLabels",
    "current_map_context",
    "default_model_map_labels",
    "default_map_tap",
    "emit_safely",
    "map_call_context",
    "set_default_map_clock",
    "set_default_map_tap",
    "set_map_event_delivery",
]


class MapTap(Protocol):
    """Sink for live map pulses. Implementations must never block."""

    def emit(self, event: MapEvent) -> None: ...


@dataclass(frozen=True)
class ModelMapLabels:
    model: Callable[[object], str | None]
    host: Callable[[str], str | None]


_default_tap: MapTap | None = None
_default_labels: ModelMapLabels | None = None
_default_clock: Callable[[], datetime] | None = None
_delivery_submit: Callable[[MapTap, MapEvent], None] | None = None
_delivery_warning_lock = Lock()
_delivery_warning_shown = False
logger = logging.getLogger(__name__)


def set_map_event_delivery(delivery: Callable[[MapTap, MapEvent], None] | None) -> None:
    global _delivery_submit, _delivery_warning_shown
    with _delivery_warning_lock:
        _delivery_submit = delivery
        _delivery_warning_shown = False


def set_default_map_tap(tap: MapTap | None, labels: ModelMapLabels | None = None) -> None:
    global _default_tap, _default_labels
    _default_tap = tap
    _default_labels = labels if tap is not None else None


def set_default_map_clock(clock: Callable[[], datetime] | None) -> None:
    global _default_clock
    _default_clock = clock


def default_map_tap() -> MapTap | None:
    return _default_tap


def default_model_map_labels() -> ModelMapLabels | None:
    return _default_labels


def emit_safely(tap: MapTap | None, event: MapEvent) -> None:
    if tap is None:
        return
    delivery = _delivery_submit
    if delivery is None:
        _warn_missing_delivery()
        return
    try:
        delivery(tap, event)
    except Exception:
        logger.debug("Map event queue unavailable", exc_info=False)


def _warn_missing_delivery() -> None:
    global _delivery_warning_shown
    with _delivery_warning_lock:
        if not _delivery_warning_shown:
            logger.warning("Map event delivery is not configured")
            _delivery_warning_shown = True


def _report_safely(report: Callable[[], None]) -> None:
    try:
        report()
    except Exception:
        logger.debug("Model map reporting failed", exc_info=False)


@dataclass
class MapCallContext:
    """Which execution the model calls in flight belong to."""

    run_id: str
    project_id: str | None
    task_id: str | None
    agent_id: str
    request_id: str
    started_at: datetime
    calls: int = 0
    tool_calls: int = 0
    elapsed_ms: int = 0


_current: ContextVar[MapCallContext | None] = ContextVar("asf_map_context", default=None)


def current_map_context() -> MapCallContext | None:
    """The execution context tool wrappers attribute their pulses to."""
    return _current.get()


@contextmanager
def map_call_context(request: AgentRequest, started_at: datetime) -> Iterator[None]:
    """Marks the enclosed work as one agent execution for map pulses."""
    run_id = request.metadata.get("runId")
    if not isinstance(run_id, str) or not run_id or not request.agent_id:
        yield
        return
    ctx = MapCallContext(
        run_id=run_id,
        project_id=request.project_id,
        task_id=request.task_id,
        agent_id=request.agent_id,
        request_id=request.request_id,
        started_at=started_at,
    )
    token = _current.set(ctx)
    try:
        yield
    finally:
        _current.reset(token)


class MapTapGateway:
    """ModelGateway wrapper reporting one pulse pair per model call."""

    def __init__(
        self,
        inner: ModelGateway,
        tap: MapTap,
        clock: Callable[[], datetime] | None = None,
        labels: ModelMapLabels | None = None,
    ) -> None:
        self._inner = inner
        self._tap = tap
        self._clock = clock
        self._labels = labels

    def complete(self, request: ModelRequest) -> ModelResponse:
        ctx = _current.get()
        if ctx is None:
            return self._inner.complete(request)
        ctx.calls += 1
        span = self._prepare_span(request, ctx)
        if span is None:
            return self._inner.complete(request)
        _report_safely(partial(self._emit_start, ctx, span))
        started = perf_counter()
        try:
            response = self._inner.complete(request)
        except Exception as error:
            _report_safely(partial(self._emit_error, ctx, span, started, error))
            raise
        _report_safely(partial(self._emit_end, ctx, span, started, response))
        return response

    def _prepare_span(self, request: ModelRequest, ctx: MapCallContext) -> _CallSpan | None:
        try:
            return _CallSpan(
                span_id=f"{ctx.request_id}:model:{ctx.calls}",
                start_ts=_call_start(ctx, self._clock),
                host=self._endpoint_label(request),
                model=self._configured_model(request),
                chars=_prompt_chars(request),
                attempt=ctx.calls,
            )
        except Exception:
            logger.debug("Model map attribution failed", exc_info=False)
            return None

    def _endpoint_label(self, request: ModelRequest) -> str | None:
        if self._labels is None:
            return None
        resolver = getattr(self._inner, "endpoint_label", None)
        if not callable(resolver):
            return None
        agent_id = request.metadata.get("agentId")
        try:
            label = resolver(agent_id if isinstance(agent_id, str) else None)
            return self._labels.host(label) if isinstance(label, str) else None
        except Exception:
            logger.debug("Model map host unavailable", exc_info=False)
            return None

    def _configured_model(self, request: ModelRequest) -> str | None:
        if self._labels is None:
            return None
        resolver = getattr(self._inner, "map_model_label", None)
        if not callable(resolver):
            return None
        agent_id = request.metadata.get("agentId")
        try:
            return self._labels.model(resolver(agent_id if isinstance(agent_id, str) else None))
        except Exception:
            logger.debug("Model map label unavailable", exc_info=False)
            return None

    def _base(self, ctx: MapCallContext, span_id: str, suffix: str, ts: datetime) -> dict[str, Any]:
        return {
            "id": f"{span_id}:{suffix}",
            "ts": ts,
            "run_id": ctx.run_id,
            "span_id": span_id,
            "type": "model",
            "station": "model",
            "action": "think",
            "task_id": ctx.task_id,
            "agent_id": ctx.agent_id,
            "parent_id": ctx.request_id,
        }

    def _emit_start(self, ctx: MapCallContext, span: _CallSpan) -> None:
        event = MapEvent(
            **self._base(ctx, span.span_id, "start", span.start_ts),
            phase="start",
            status="running",
            label=clean_label(_labelled(span.model or "model", span.host)),
            model=span.model,
            attempt=span.attempt,
            prompt_chars=span.chars,
        )
        emit_safely(self._tap, event)

    def _emit_error(
        self, ctx: MapCallContext, span: _CallSpan, started: float, error: Exception
    ) -> None:
        end_ts, duration_ms = _call_end(ctx, span.start_ts, started)
        event = MapEvent(
            **self._base(ctx, span.span_id, "end", end_ts),
            phase="end",
            status="error",
            label=clean_label("model call failed"),
            duration_ms=duration_ms,
            attempt=span.attempt,
            prompt_chars=span.chars,
            error_code=_safe_error_code(error),
        )
        emit_safely(self._tap, event)

    def _emit_end(
        self, ctx: MapCallContext, span: _CallSpan, started: float, response: ModelResponse
    ) -> None:
        kind = classify_finish_reason(response.finish_reason)
        if kind == "blocked":
            status: MapStatus = "blocked"
        elif kind == "truncated":
            status = "error"
        else:
            status = "ok"
        end_ts, duration_ms = _call_end(ctx, span.start_ts, started)
        event = MapEvent(
            **self._base(ctx, span.span_id, "end", end_ts),
            phase="end",
            status=status,
            label=clean_label(_labelled(span.model or "model", span.host)),
            model=span.model,
            duration_ms=duration_ms,
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            attempt=span.attempt,
            prompt_chars=span.chars,
            error_code="LLM_OUTPUT_TRUNCATED" if kind == "truncated" else None,
        )
        emit_safely(self._tap, event)


def _safe_error_code(error: Exception) -> str:
    if isinstance(error, ModelGatewayError) and error.code in ALLOWED_GATEWAY_ERROR_CODES:
        return error.code
    return "MODEL_ERROR"


@dataclass(frozen=True)
class _CallSpan:
    """One model call's map facts, gathered before the call runs."""

    span_id: str
    start_ts: datetime
    host: str | None
    model: str | None
    chars: int
    attempt: int


def _call_start(ctx: MapCallContext, clock: Callable[[], datetime] | None) -> datetime:
    floor = ctx.started_at + timedelta(milliseconds=ctx.elapsed_ms)
    wall = clock if clock is not None else _default_clock
    if wall is None:
        return floor
    return max(wall(), floor)


def _call_end(ctx: MapCallContext, start_ts: datetime, started: float) -> tuple[datetime, int]:
    duration_ms = int((perf_counter() - started) * 1000)
    end_ts = start_ts + timedelta(milliseconds=duration_ms)
    ctx.elapsed_ms = int((end_ts - ctx.started_at).total_seconds() * 1000)
    return end_ts, duration_ms


def _labelled(name: str, host: str | None) -> str:
    if host:
        return f"{name} @{host}"
    return name


def _prompt_chars(request: ModelRequest) -> int:
    return sum(_content_chars(message.content) for message in request.messages)


def _content_chars(content: Any) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(_part_chars(part) for part in content)
    return 0


def _part_chars(part: Any) -> int:
    if isinstance(part, str):
        return len(part)
    text = part.get("text") if isinstance(part, Mapping) else getattr(part, "text", None)
    return len(text) if isinstance(text, str) else 0
