"""Step and gate pulses for the live map, translated from engine events.

The engine already publishes an ActivityEvent for every step start,
approval decision, AI review and workflow outcome. This wrapper sits
on that publisher (in the demo assembly the metrics object doubles
as it), translates the events that carry a run id into map pulses,
and forwards everything to the wrapped publisher untouched. Agent
and model pulses come from the agent-side tap instead; the two
streams merge in the hub.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from asf.api.service.map_hub import MapHub, active_map_hub, live_map_enabled, set_active_map_hub
from asf.common.map_delivery import configure_map_delivery, submit_map_event
from asf.contracts.map_events import MapEvent, MapStatus
from asf.contracts.models import ActivityEvent, AgentRequest, AgentResult
from asf.integrations.hosting.actions import ProfileSource, build_hosting_actions
from asf.integrations.hosting.http import Transport, UrllibTransport
from asf.models.map_tap import (
    ModelMapLabels,
    current_map_context,
    emit_safely,
    map_call_context,
    set_default_map_clock,
    set_default_map_tap,
    set_map_event_delivery,
)
from asf.tools.fake import InMemoryRepository, ScriptedSandbox
from asf.tools.local import WorkspaceRepository, WorkspaceSandbox
from asf.tools.map_file_trust import MapFileLabels, RootProvider, RunFileTrust
from asf.tools.map_label_policy import (
    MapHostLabels,
    configured_model_label,
    load_label_policy,
    normalize_host,
)
from asf.tools.map_wrap import MapRepository, MapSandbox, MapTransport
from asf.tools.ports import RepositoryPort, SandboxPort

__all__ = [
    "MapPublisher",
    "build_map_hosting_actions",
    "build_map_tool_ports",
    "install_live_map",
    "map_transport",
    "wrap_actions_for_map",
    "wrap_live_map_publisher",
    "wrap_tool_ports",
]

ActionHandler = Callable[[AgentRequest], AgentResult]

_TERMINAL = {"WORKFLOW_COMPLETED", "WORKFLOW_FAILED", "WORKFLOW_CANCELLED", "WORKFLOW_BLOCKED"}
_file_trust = RunFileTrust()
_label_policy = load_label_policy({})
_PULSE_LABELS = {
    "STEP_STARTED": "Step started",
    "AI_REVIEW_STARTED": "Review started",
    "APPROVAL_DECIDED": "Approval decided",
    "WORKFLOW_ESCALATED": "Workflow escalated",
    "WORKFLOW_BLOCKED": "Workflow blocked",
    "WORKFLOW_COMPLETED": "Workflow completed",
    "WORKFLOW_FAILED": "Workflow failed",
    "WORKFLOW_CANCELLED": "Workflow cancelled",
}


def _pulse(event: ActivityEvent, run_id: str, **fields: Any) -> MapEvent:
    return MapEvent(
        id=uuid.uuid4().hex,
        ts=event.timestamp,
        run_id=run_id,
        span_id=event.id,
        label=_PULSE_LABELS.get(event.event_type, "Workflow event"),
        task_id=event.task_id,
        project_id=event.project_id,
        **fields,
    )


def _step_pulse(event: ActivityEvent, run_id: str) -> MapEvent:
    step_id = event.metadata.get("stepId")
    return _pulse(
        event,
        run_id,
        type="step",
        station="agents",
        phase="moment",
        status="running",
        step_id=step_id if isinstance(step_id, str) else None,
    )


def _review_pulse(event: ActivityEvent, run_id: str) -> MapEvent:
    return _pulse(event, run_id, type="gate", station="gates", phase="moment", status="running")


def _decision_pulse(event: ActivityEvent, run_id: str) -> MapEvent:
    status: MapStatus = "error" if "reject" in event.message.lower() else "ok"
    return _pulse(event, run_id, type="gate", station="gates", phase="moment", status=status)


def _escalation_pulse(event: ActivityEvent, run_id: str) -> MapEvent:
    return _pulse(event, run_id, type="gate", station="gates", phase="moment", status="blocked")


def _terminal_pulse(event: ActivityEvent, run_id: str) -> MapEvent:
    return _pulse(
        event, run_id, type="run", station="core", phase="moment", status=_terminal_status(event)
    )


def _terminal_status(event: ActivityEvent) -> MapStatus:
    if event.event_type == "WORKFLOW_COMPLETED":
        return "ok"
    if event.event_type == "WORKFLOW_FAILED":
        return "error"
    return "blocked"


_BUILDERS: dict[str, Callable[[ActivityEvent, str], MapEvent]] = {
    "STEP_STARTED": _step_pulse,
    "AI_REVIEW_STARTED": _review_pulse,
    "APPROVAL_DECIDED": _decision_pulse,
    "WORKFLOW_ESCALATED": _escalation_pulse,
    "WORKFLOW_BLOCKED": _terminal_pulse,
    "WORKFLOW_COMPLETED": _terminal_pulse,
    "WORKFLOW_FAILED": _terminal_pulse,
    "WORKFLOW_CANCELLED": _terminal_pulse,
}


def _translate(event: ActivityEvent, hub: MapHub) -> None:
    run_id = event.metadata.get("runId")
    if not isinstance(run_id, str) or not run_id:
        return
    builder = _BUILDERS.get(event.event_type)
    if builder is None:
        return
    try:
        emit_safely(hub, builder(event, run_id))
    finally:
        if event.event_type in _TERMINAL:
            _file_trust.release(run_id)


class MapPublisher:
    """EventPublisher wrapper: translates, then forwards untouched."""

    def __init__(self, inner: Any, hub: MapHub) -> None:
        self._inner = inner
        self._hub = hub

    def publish(self, event: ActivityEvent) -> None:
        # The map must never break event delivery.
        with suppress(Exception):
            _translate(event, self._hub)
        publish = getattr(self._inner, "publish", None)
        if publish is not None:
            publish(event)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def install_live_map(budget: Any) -> MapHub:
    """Creates the hub and installs it as the agents' default tap.

    Called from the demo assembly BEFORE the agent registry is built:
    agents pick the tap up when they wrap their model gateway, so the
    hub must already be the default by then.
    """
    global _file_trust, _label_policy
    _file_trust = RunFileTrust()
    _label_policy = load_label_policy(os.environ)
    hub = MapHub()
    configure_map_delivery(*hub.delivery_limits())
    set_map_event_delivery(submit_map_event)
    limit_tokens = _sum_limits(budget.max_prompt_tokens, budget.max_completion_tokens)
    hub.set_budget_limits(limit_tokens, budget.max_model_calls)
    set_active_map_hub(hub)
    set_default_map_tap(hub, ModelMapLabels(configured_model_label, normalize_host))
    set_default_map_clock(lambda: datetime.now(UTC))
    return hub


def _sum_limits(prompt: int | None, completion: int | None) -> int | None:
    parts = [value for value in (prompt, completion) if value is not None]
    if not parts:
        return None
    return sum(parts)


def wrap_live_map_publisher(inner: Any) -> Any:
    """Wraps the demo's publisher with the translator, when enabled."""
    hub = active_map_hub()
    if hub is None or inner is None:
        return inner
    return MapPublisher(inner, hub)


def wrap_actions_for_map(
    actions: Mapping[str, ActionHandler],
    clock: Callable[[], datetime],
) -> dict[str, ActionHandler]:
    """Gives workflow actions a map context for their tool pulses.

    Actions (run-pipeline, await-merge) are invoked by the engine
    outside any agent execution, so nothing ambient names their run;
    wrapping the handler enters the same context an agent execution
    would, and the hosting transport's pulses attribute to the run.
    """

    def wrap(handler: ActionHandler) -> ActionHandler:
        def run(request: AgentRequest) -> AgentResult:
            with map_call_context(request, clock()):
                return handler(request)

        return run

    return {name: wrap(handler) for name, handler in actions.items()}


def wrap_tool_ports(
    repository: RepositoryPort,
    sandbox: SandboxPort,
    workspace: Any,
) -> tuple[RepositoryPort, SandboxPort]:
    """Wraps the workspace ports so file and shell calls pulse."""
    labels = MapFileLabels(
        _label_policy, _file_trust, workspace.bound_run, lambda: _root_for_run(workspace)
    )
    return (
        MapRepository(repository, workspace.bound_run, workspace.bound_project, labels),
        MapSandbox(sandbox, workspace.bound_run, workspace.bound_project, labels),
    )


def _root_for_run(workspace: Any) -> RootProvider | None:
    project_id = workspace.bound_project()
    run_id = workspace.bound_run()
    if not project_id or not run_id:
        return None

    def resolve() -> Any:
        worktrees = workspace.worktrees
        if worktrees is not None and worktrees.has_worktree(project_id, run_id):
            return worktrees.worktree_path(project_id, run_id)
        if worktrees is None or workspace.workspace_settings_of(project_id).mode == "direct":
            return workspace.plain_root(project_id)
        return None

    return resolve


def map_transport(workspace: Any, profiles: ProfileSource | None = None) -> Transport:
    """The hosting transport wrapped so HTTP calls pulse by host."""
    labels = MapHostLabels(_label_policy, lambda: _hosting_hosts(workspace, profiles))
    return MapTransport(UrllibTransport(), workspace.bound_run, workspace.bound_project, labels)


def _hosting_hosts(workspace: Any, profiles: ProfileSource | None) -> frozenset[str] | None:
    if profiles is None:
        return None
    context = current_map_context()
    project_id = context.project_id if context is not None else workspace.bound_project()
    if not project_id:
        return None
    profile = profiles(project_id)
    repository = profile.get("repository") if profile is not None else None
    if not isinstance(repository, Mapping):
        return None
    return _repository_hosts(repository)


def _repository_hosts(repository: Mapping[str, Any]) -> frozenset[str] | None:
    provider, url = repository.get("provider"), repository.get("url")
    if provider not in ("github", "gitlab") or not isinstance(url, str):
        return None
    host = normalize_host(url)
    if host is None:
        return None
    hosts = {host}
    if provider == "github" and host == "github.com":
        hosts.add("api.github.com")
    return frozenset(hosts)


def build_map_tool_ports(workspace: Any) -> tuple[RepositoryPort, SandboxPort]:
    """The demo's workspace ports, map-wrapped when the map is on."""
    repository: RepositoryPort = WorkspaceRepository(workspace, InMemoryRepository())
    sandbox: SandboxPort = WorkspaceSandbox(workspace, ScriptedSandbox())
    if live_map_enabled():
        return wrap_tool_ports(repository, sandbox, workspace)
    return repository, sandbox


def _with_worktree_metadata(
    actions: dict[str, ActionHandler],
    workspace: Any,
) -> dict[str, ActionHandler]:
    worktrees = workspace.worktree_manager() if hasattr(workspace, "worktree_manager") else None
    if worktrees is None or "run-pipeline" not in actions:
        return actions
    orig = actions["run-pipeline"]

    def _wrapped(request: Any) -> Any:
        run_id = request.metadata.get("runId")
        if isinstance(run_id, str) and worktrees.has_worktree(request.project_id, run_id):
            wt_path = str(worktrees.worktree_path(request.project_id, run_id))
            request = request.model_copy(
                update={"metadata": {**request.metadata, "worktreePath": wt_path}}
            )
        return orig(request)

    return {**actions, "run-pipeline": _wrapped}


def build_map_hosting_actions(
    profiles: ProfileSource,
    clock: Callable[[], datetime],
    tokens: Callable[[str], str | None],
    workspace: Any,
) -> dict[str, ActionHandler]:
    """The hosting actions with a pulsing transport and map context."""
    transport = map_transport(workspace, profiles) if live_map_enabled() else None
    actions = build_hosting_actions(
        profiles=profiles, clock=clock, tokens=tokens, transport=transport
    )
    actions = _with_worktree_metadata(actions, workspace)
    if live_map_enabled():
        return wrap_actions_for_map(actions, clock)
    return actions
