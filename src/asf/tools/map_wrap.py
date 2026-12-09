"""Live map wrappers for the tool ports: files, shell, network.

Assembly wraps the real RepositoryPort, SandboxPort and hosting
Transport with these when the live map is enabled, so every file
read, command run and HTTP call reports a pulse pair to the map.
A pulse carries a sanitized label only - the last two path levels,
the command name without arguments, the URL's host - never content,
arguments, headers or bodies, so a token riding in any of those can
never reach the map. Reporting is fail-safe: it resolves its
attribution from the ambient map context (an agent execution, a
wrapped workflow action) or the workspace binding, stays silent
when neither names a run, and can never change the wrapped call's
result, timing contract or exceptions.
"""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from time import perf_counter

from asf.contracts.map_events import (
    MapAction,
    MapEvent,
    MapPhase,
    MapStation,
    MapStatus,
    shell_label,
)
from asf.integrations.hosting.http import HttpResponse, Transport
from asf.models.map_tap import current_map_context, default_map_tap, emit_safely
from asf.tools.changeset import ChangeSet
from asf.tools.local_process import dispatch_observer_notification
from asf.tools.map_file_trust import MapFileLabels
from asf.tools.map_label_policy import (
    MapHostLabels,
    MapLabelPolicy,
    is_test_command,
    load_label_policy,
)
from asf.tools.map_wrap_status import observation_status
from asf.tools.ports import (
    CommandObservation,
    CommandSpec,
    FileObservation,
    MapCommandCallback,
    MapFileCallback,
    RepositoryPort,
    SandboxPort,
    SandboxResult,
    SandboxRunOptions,
)

__all__ = ["MapRepository", "MapSandbox", "MapTransport"]

BoundValue = Callable[[], str | None]
logger = logging.getLogger(__name__)
_DEFAULT_LABEL_POLICY = load_label_policy({})
_TOOL_CALL_LOCK = threading.Lock()
_BOUND_TOOL_CALLS = itertools.count(1)


@dataclass(frozen=True)
class _Outcome:
    error_code: str | None = None
    duration_ms: int | None = None


@dataclass(frozen=True)
class _PulseSpec:
    station: MapStation
    label: str
    action: MapAction | None = None
    command_index: int | None = None
    command_total: int | None = None
    at: datetime | None = None


@dataclass
class _Span:
    span_id: str
    run_id: str
    spec: _PulseSpec
    task_id: str | None
    project_id: str | None
    agent_id: str | None
    parent_id: str | None
    started_at: datetime
    started_perf: float


class _Reporter:
    """Emits pulse pairs attributed to the current execution."""

    def __init__(self, bound_run: BoundValue | None, bound_project: BoundValue | None) -> None:
        self._bound_run = bound_run
        self._bound_project = bound_project

    def start(self, spec: _PulseSpec) -> _Span | None:
        try:
            return self._start(spec)
        except Exception:
            logger.debug("Map span start failed", exc_info=False)
            return None

    def _start(self, spec: _PulseSpec) -> _Span | None:
        tap = default_map_tap()
        if tap is None:
            return None
        span = self._attributed_span(spec)
        if span is None:
            return None
        emit_safely(tap, self._event(span, "start", "running", _Outcome()))
        return span

    def end(
        self,
        span: _Span | None,
        status: MapStatus,
        error_code: str | None = None,
        duration_ms: int | None = None,
    ) -> datetime | None:
        try:
            return self._end(span, status, _Outcome(error_code, duration_ms))
        except Exception:
            logger.debug("Map span end failed", exc_info=False)
            return None

    def _end(self, span: _Span | None, status: MapStatus, outcome: _Outcome) -> datetime | None:
        if span is None:
            return None
        tap = default_map_tap()
        if tap is None:
            return None
        duration_ms = outcome.duration_ms
        if duration_ms is None:
            duration_ms = int((perf_counter() - span.started_perf) * 1000)
        end = _Outcome(outcome.error_code, duration_ms)
        emit_safely(tap, self._event(span, "end", status, end))
        return span.started_at + timedelta(milliseconds=duration_ms)

    def _attributed_span(self, spec: _PulseSpec) -> _Span | None:
        ctx = current_map_context()
        if ctx is not None:
            with _TOOL_CALL_LOCK:
                ctx.tool_calls += 1
                tool_call = ctx.tool_calls
            return _Span(
                span_id=f"{ctx.request_id}:tool:{tool_call}",
                run_id=ctx.run_id,
                spec=spec,
                task_id=ctx.task_id,
                project_id=None,
                agent_id=ctx.agent_id,
                parent_id=ctx.request_id,
                started_at=spec.at or datetime.now(UTC),
                started_perf=perf_counter(),
            )
        return self._bound_span(spec)

    def _bound_span(self, spec: _PulseSpec) -> _Span | None:
        run_id = self._bound_run() if self._bound_run is not None else None
        if not run_id:
            return None
        with _TOOL_CALL_LOCK:
            tool_call = next(_BOUND_TOOL_CALLS)
        return _Span(
            span_id=f"run:{run_id}:tool:{tool_call}",
            run_id=run_id,
            spec=spec,
            task_id=None,
            project_id=self._bound_project() if self._bound_project is not None else None,
            agent_id=None,
            parent_id=None,
            started_at=spec.at or datetime.now(UTC),
            started_perf=perf_counter(),
        )

    def _event(
        self, span: _Span, phase: MapPhase, status: MapStatus, outcome: _Outcome
    ) -> MapEvent:
        return _span_event(span, phase, status, outcome)

    def file_counts(self, span: _Span | None, observation: FileObservation) -> None:
        _emit_file_counts(span, observation)


def _span_event(span: _Span, phase: MapPhase, status: MapStatus, outcome: _Outcome) -> MapEvent:
    ts = span.started_at
    if phase == "end" and outcome.duration_ms is not None:
        ts = ts + timedelta(milliseconds=outcome.duration_ms)
    return MapEvent(
        id=f"{span.span_id}:{phase}",
        ts=ts,
        run_id=span.run_id,
        span_id=span.span_id,
        type="tool",
        station=span.spec.station,
        phase=phase,
        status=status,
        label=span.spec.label,
        task_id=span.task_id,
        project_id=span.project_id,
        agent_id=span.agent_id,
        parent_id=span.parent_id,
        duration_ms=outcome.duration_ms,
        error_code=outcome.error_code,
        action=span.spec.action,
        command_index=span.spec.command_index,
        command_total=span.spec.command_total,
    )


def _emit_file_counts(span: _Span | None, observation: FileObservation) -> None:
    try:
        if span is None or observation.lines_added is None or observation.lines_removed is None:
            return
        tap = default_map_tap()
        if tap is None:
            return
        event = _span_event(span, "moment", "running", _Outcome()).model_copy(
            update={
                "id": f"{span.span_id}:counts",
                "ts": datetime.now(UTC),
                "metadata_update": True,
                "lines_added": observation.lines_added,
                "lines_removed": observation.lines_removed,
            }
        )
        emit_safely(tap, event)
    except Exception:
        logger.debug("Map file count update failed", exc_info=False)


def _emit_detached_file_counts(
    span: _Span | None,
    callback: Callable[[FileObservation], None] | None,
    observation: FileObservation,
) -> None:
    if callback is not None:
        dispatch_observer_notification(partial(callback, observation))
    _emit_file_counts(span, observation)


class MapRepository:
    """RepositoryPort wrapper reporting one files pulse per call."""

    def __init__(
        self,
        inner: RepositoryPort,
        bound_run: BoundValue | None = None,
        bound_project: BoundValue | None = None,
        labels: MapFileLabels | None = None,
    ) -> None:
        self._inner = inner
        self._reporter = _Reporter(bound_run, bound_project)
        self._labels = labels

    def list_tree(self, ref: str, prefix: str = "") -> tuple[str, ...]:
        label = self._file_label(prefix)
        span = self._reporter.start(_PulseSpec("files", label, "list"))
        try:
            result = self._inner.list_tree(ref, prefix)
        except Exception as error:
            self._reporter.end(span, "error", type(error).__name__)
            raise
        self._start_file_index()
        self._reporter.end(span, "ok")
        return result

    def read_file(self, path: str, ref: str, max_bytes: int = 256_000) -> str:
        return self._read_with_pulse(self._inner.read_file, path, ref, max_bytes)

    def read_base_file(self, path: str, ref: str, max_bytes: int = 256_000) -> str:
        reader = getattr(self._inner, "read_base_file", self._inner.read_file)
        return self._read_with_pulse(reader, path, ref, max_bytes)

    def base_snapshot_provenance(
        self, ref: str = "HEAD", previous_changeset: ChangeSet | None = None
    ) -> tuple[str, str] | None:
        resolver = getattr(self._inner, "base_snapshot_provenance", None)
        return resolver(ref, previous_changeset) if callable(resolver) else None

    def _read_with_pulse(
        self,
        reader: Callable[[str, str, int], str],
        path: str,
        ref: str,
        max_bytes: int,
    ) -> str:
        span = self._reporter.start(_PulseSpec("files", self._file_label(path), "read"))
        try:
            result = reader(path, ref, max_bytes)
        except Exception as error:
            self._reporter.end(span, "error", type(error).__name__)
            raise
        self._start_file_index()
        self._reporter.end(span, "ok")
        return result

    def _file_label(self, path: str) -> str:
        try:
            if self._labels is not None:
                return self._labels.label(path)
            return _DEFAULT_LABEL_POLICY.file(path, None)
        except Exception:
            logger.debug("Map file label failed", exc_info=False)
            return "file"

    def _start_file_index(self) -> None:
        if self._labels is None:
            return
        try:
            self._labels.start()
        except Exception:
            logger.debug("Map file index start failed", exc_info=False)


class MapSandbox:
    """Report file and command spans without changing sandbox outcomes."""

    def __init__(
        self,
        inner: SandboxPort,
        bound_run: BoundValue | None = None,
        bound_project: BoundValue | None = None,
        labels: MapFileLabels | None = None,
    ) -> None:
        self._inner = inner
        self._reporter = _Reporter(bound_run, bound_project)
        self._labels = labels
        self._policy = labels.policy if labels is not None else _DEFAULT_LABEL_POLICY

    def run_with_options(
        self,
        commands: Sequence[CommandSpec],
        changes: ChangeSet,
        ref: str,
        options: SandboxRunOptions,
    ) -> SandboxResult:
        runner = getattr(self._inner, "run_with_options", None)
        if not callable(runner):
            return self.run(commands, changes, ref, fail_fast=options.fail_fast)
        self._start_file_index()
        observer = _CommandObserver(commands, self._reporter, options.on_command, self._policy)
        files = _FileObserver(self._reporter, self._policy, self._labels, options.on_file)
        observed_options = replace(
            options,
            on_command=MapCommandCallback(observer.observe),
            on_file=MapFileCallback(files.observe, files.for_moment),
        )
        result = runner(commands, changes, ref, observed_options)
        self._complete_commands(observer, result)
        return result

    def _complete_commands(self, observer: _CommandObserver, result: SandboxResult) -> None:
        try:
            outcomes = tuple(
                CommandObservation(
                    index + 1,
                    "end",
                    outcome.exit_code,
                    outcome.duration_ms,
                    outcome.timed_out,
                    outcome.skipped,
                )
                for index, outcome in enumerate(result.commands)
            )
            observer.complete(outcomes)
        except Exception:
            logger.debug("Map command completion unavailable", exc_info=False)

    def _start_file_index(self) -> None:
        try:
            if self._labels is not None:
                self._labels.start()
        except Exception:
            logger.debug("Map file index start failed", exc_info=False)

    def run(
        self,
        commands: Sequence[CommandSpec],
        changes: ChangeSet,
        ref: str,
        *,
        fail_fast: bool = True,
    ) -> SandboxResult:
        if callable(getattr(self._inner, "run_with_options", None)):
            options = SandboxRunOptions(fail_fast=fail_fast)
            return self.run_with_options(commands, changes, ref, options)
        spans: list[_Span | None] = []
        if commands:
            spans.append(self._reporter.start(_command_pulse(commands, 0, self._policy)))
        try:
            result = self._inner.run(commands, changes, ref, fail_fast=fail_fast)
        except Exception as error:
            self._end_failed(spans, commands, error)
            raise
        self._end_sequence(spans, commands, result)
        return result

    def _end_sequence(
        self, spans: list[_Span | None], commands: Sequence[CommandSpec], result: SandboxResult
    ) -> None:
        at: datetime | None = None
        for index in range(len(commands)):
            span = spans[index] if index < len(spans) else None
            outcome = result.commands[index] if index < len(result.commands) else None
            if outcome is None:
                at = self._reporter.end(span, "blocked", None, 0)
            else:
                status, code = observation_status(outcome)
                at = self._reporter.end(span, status, code, outcome.duration_ms)
            if index + 1 < len(commands):
                spans.append(
                    self._reporter.start(_command_pulse(commands, index + 1, self._policy, at))
                )

    def _end_failed(
        self, spans: list[_Span | None], commands: Sequence[CommandSpec], error: Exception
    ) -> None:
        at = self._reporter.end(spans[0] if spans else None, "error", type(error).__name__)
        for index in range(1, len(commands)):
            span = self._reporter.start(_command_pulse(commands, index, self._policy, at))
            at = self._reporter.end(span, "blocked", None, 0)


class _FileObserver:
    def __init__(
        self,
        reporter: _Reporter,
        policy: MapLabelPolicy,
        labels: MapFileLabels | None,
        callback: Callable[[FileObservation], None] | None,
    ) -> None:
        self._reporter = reporter
        self._policy = policy
        self._labels = labels
        self._callback = callback
        self._spans: dict[str, _Span | None] = {}

    def observe(self, observation: FileObservation) -> None:
        if self._callback is not None:
            dispatch_observer_notification(partial(self._callback, observation))
        if observation.phase == "start":
            label = self._label(observation.path)
            at = observation.timing.at if observation.timing is not None else None
            self._spans[observation.path] = self._reporter.start(
                _PulseSpec("files", label, observation.operation, at=at)
            )
        elif observation.phase == "end":
            status: MapStatus = "error" if observation.error_code else "ok"
            duration = observation.timing.duration_ms if observation.timing is not None else None
            self._reporter.end(
                self._spans.get(observation.path), status, observation.error_code, duration
            )
        else:
            self._reporter.file_counts(self._spans.get(observation.path), observation)

    def for_moment(self, path: str) -> Callable[[FileObservation], None] | None:
        span = self._spans.pop(path, None)
        if span is None and self._callback is None:
            return None
        return MapFileCallback(partial(_emit_detached_file_counts, span, self._callback))

    def _label(self, path: str) -> str:
        try:
            if self._labels is not None:
                return self._labels.label(path)
            return self._policy.file(path, None)
        except Exception:
            logger.debug("Map file label failed", exc_info=False)
            return "file"


class _CommandObserver:
    def __init__(
        self,
        commands: Sequence[CommandSpec],
        reporter: _Reporter,
        callback: Callable[[CommandObservation], None] | None,
        policy: MapLabelPolicy,
    ) -> None:
        self._commands = commands
        self._reporter = reporter
        self._callback = callback
        self._policy = policy
        self._spans: dict[int, _Span | None] = {}
        self._ended: set[int] = set()

    def observe(self, observation: CommandObservation) -> None:
        if self._callback is not None:
            dispatch_observer_notification(partial(self._callback, observation))
        index = observation.index - 1
        if not 0 <= index < len(self._commands):
            return
        if observation.phase == "start":
            self._spans[index] = self._reporter.start(
                _command_pulse(self._commands, index, self._policy)
            )
            return
        span = self._spans.get(index)
        status, code = observation_status(observation)
        self._reporter.end(span, status, code, observation.duration_ms)
        self._ended.add(index)

    def complete(self, outcomes: Sequence[CommandObservation]) -> None:
        for index, outcome in enumerate(outcomes):
            if index >= len(self._commands) or index in self._ended:
                continue
            span = self._spans.get(index)
            if index not in self._spans:
                span = self._reporter.start(_command_pulse(self._commands, index, self._policy))
            status, code = observation_status(outcome)
            self._reporter.end(span, status, code, outcome.duration_ms)
            self._ended.add(index)


def _command_pulse(
    commands: Sequence[CommandSpec],
    index: int,
    policy: MapLabelPolicy,
    at: datetime | None = None,
) -> _PulseSpec:
    spec = commands[index]
    return _PulseSpec(
        station="shell",
        label=policy.command(_command_label(spec)),
        action="test" if is_test_command(spec.argv) else "run",
        command_index=index + 1,
        command_total=len(commands),
        at=at,
    )


def _command_label(spec: CommandSpec) -> str:
    return shell_label(spec.argv[0]) if spec.argv else shell_label("")


class MapTransport:
    """Hosting Transport wrapper reporting one network pulse per call.

    Headers and body pass through untouched and are never read: the
    pulse label is the URL's host, nothing else about the request.
    """

    def __init__(
        self,
        inner: Transport,
        bound_run: BoundValue | None = None,
        bound_project: BoundValue | None = None,
        labels: MapHostLabels | None = None,
    ) -> None:
        self._inner = inner
        self._reporter = _Reporter(bound_run, bound_project)
        self._labels = labels

    def __call__(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
    ) -> HttpResponse:
        label = self._labels.label(url) if self._labels is not None else "host"
        span = self._reporter.start(_PulseSpec("network", label, "fetch"))
        try:
            response = self._inner(method, url, headers, body)
        except Exception as error:
            self._reporter.end(span, "error", type(error).__name__)
            raise
        if response.status >= 400:
            self._reporter.end(span, "error", f"HTTP_{response.status}")
        else:
            self._reporter.end(span, "ok")
        return response
