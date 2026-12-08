"""Ordering and source labels for the activity feed.

``QueriesMixin.list_activity`` needs two things before it can hand events to the
dashboard: the ``sourceId`` label an event gets, and the newest-first order that
the feed has always shown. Both live here so the query stays a query, and so the
ordering rule is testable on its own.
"""

from __future__ import annotations

import heapq
from typing import Any

from asf.contracts.models import ActivityEvent

__all__ = ["activity_source_id", "newest_first"]


def activity_source_id(event: ActivityEvent) -> str:
    """The dashboard's ``sourceId`` for an event (its agent, else its workflow)."""
    return event.agent_id or event.workflow_id or "orchestrator"


def newest_first(events: list[ActivityEvent], limit: Any) -> list[ActivityEvent]:
    """Newest first, cut to ``limit`` when one is given.

    ``heapq.nlargest`` is documented to equal ``sorted(..., reverse=True)[:n]``,
    tie order included, so the answer is exactly what the old full sort gave;
    it is O(n log limit) instead of O(n log n) and never materialises the whole
    sorted list.
    """
    if limit is None:
        return sorted(events, key=lambda event: event.timestamp, reverse=True)
    return heapq.nlargest(max(int(limit), 0), events, key=lambda event: event.timestamp)
