"""GET /activity: the same answer as the old full-scan query, in less work."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from asf.api.service.queries import QueriesMixin
from asf.contracts.models import ActivityEvent


@dataclass
class StubRun:
    task_id: str
    observations: list[Any] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)


@dataclass
class StubObservation:
    event: ActivityEvent | None


@dataclass
class StubMetrics:
    pending: list[ActivityEvent]

    def events(self) -> list[ActivityEvent]:
        return list(self.pending)


BASE = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def event(
    event_id: str,
    *,
    minute: int,
    project: str = "proj-1",
    task: str | None = "task-1",
    agent: str | None = "agent-spec",
    workflow: str | None = "run-1",
) -> ActivityEvent:
    return ActivityEvent(
        id=event_id,
        timestamp=BASE + timedelta(minutes=minute),
        project_id=project,
        task_id=task,
        workflow_id=workflow,
        agent_id=agent,
        event_type="STEP_COMPLETED",
        message=f"event {event_id}",
    )


def sample_runs() -> list[StubRun]:
    parent = StubRun(
        task_id="task-1",
        observations=[
            StubObservation(event("e1", minute=1)),
            StubObservation(event("e2", minute=2)),
            StubObservation(None),
        ],
    )
    child = StubRun(
        task_id="task-1-part-1",
        observations=[
            StubObservation(event("e3", minute=2)),
            StubObservation(event("e4", minute=5, agent=None, workflow=None)),
        ],
        context={"split": {"parentTaskId": "task-1"}},
    )
    other_project = StubRun(
        task_id="task-9",
        observations=[StubObservation(event("e5", minute=6, project="proj-2", task="task-9"))],
    )
    return [parent, child, other_project]


def reader_with(runs: list[StubRun], metrics: StubMetrics | None = None) -> QueriesMixin:
    reader = QueriesMixin.__new__(QueriesMixin)
    reader._metrics = metrics
    reader._runs = lambda: runs
    return reader


def legacy_list_activity(reader: QueriesMixin, criteria: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The pre-change implementation, kept verbatim as the reference."""
    events: dict[str, ActivityEvent] = {}
    for run in reader._runs():
        for observation in run.observations:
            if observation.event is not None:
                events.setdefault(observation.event.id, observation.event)
    if reader._metrics is not None and hasattr(reader._metrics, "events"):
        for metric_event in reader._metrics.events():
            events.setdefault(metric_event.id, metric_event)
    ordered = sorted(events.values(), key=lambda item: item.timestamp, reverse=True)
    views = [reader._activity_view(item) for item in ordered]
    if criteria.get("agentId"):
        views = [view for view in views if view["sourceId"] == criteria["agentId"]]
    if criteria.get("taskId"):
        wanted = {criteria["taskId"]}
        for run in reader._runs():
            split = run.context.get("split") if isinstance(run.context, Mapping) else None
            if isinstance(split, Mapping) and split.get("parentTaskId") == criteria["taskId"]:
                wanted.add(run.task_id)
        views = [view for view in views if view.get("taskId") in wanted]
    if criteria.get("projectId"):
        views = [view for view in views if view.get("projectId") == criteria["projectId"]]
    if criteria.get("limit") is not None:
        views = views[: int(criteria["limit"])]
    return views


CASES = [
    {},
    {"limit": 1},
    {"limit": 3},
    {"limit": 10},
    {"limit": 0},
    {"limit": "2"},
    {"agentId": "agent-spec"},
    {"agentId": "agent-spec", "limit": 2},
    {"agentId": "orchestrator"},
    {"taskId": "task-1"},
    {"taskId": "task-1", "limit": 2},
    {"taskId": "task-9", "projectId": "proj-2"},
    {"projectId": "proj-1", "limit": 1},
    {"projectId": "proj-9"},
]


@pytest.mark.parametrize("criteria", CASES)
def test_the_result_matches_the_old_query(criteria: dict[str, Any]) -> None:
    runs = sample_runs()
    metrics = StubMetrics(pending=[event("m1", minute=4, agent=None, workflow=None)])

    assert reader_with(runs, metrics).list_activity(criteria) == legacy_list_activity(
        reader_with(runs, metrics), criteria
    )


def test_views_are_built_only_for_the_events_that_survive_the_limit() -> None:
    runs = sample_runs()
    reader = reader_with(runs)
    built: list[str] = []
    reader._activity_view = lambda item: built.append(item.id) or {"id": item.id}

    assert [row["id"] for row in reader.list_activity({"limit": 2})] == ["e5", "e4"]
    assert built == ["e5", "e4"]


def test_a_limit_larger_than_the_feed_returns_everything() -> None:
    reader = reader_with(sample_runs())

    rows = reader.list_activity({"limit": 50})

    # e2 and e3 share a timestamp: the scan order decides, as it always did.
    assert [row["id"] for row in rows] == ["e5", "e4", "e2", "e3", "e1"]


def test_metrics_events_are_merged_and_deduplicated() -> None:
    duplicate = event("e2", minute=2)
    reader = reader_with(sample_runs(), StubMetrics(pending=[duplicate, event("m1", minute=9)]))

    rows = reader.list_activity({})

    assert [row["id"] for row in rows] == ["m1", "e5", "e4", "e2", "e3", "e1"]
