"""Live map endpoints: GET /map/snapshot and GET /map/events (SSE).

Registered on the app by the demo assembly only when the live map is
enabled (ASF_LIVE_MAP); with no active hub the routes do not exist,
exactly like the map itself. Same posture as /events: the local API
has no auth layer, so these endpoints share that posture and serve
only the metadata a MapEvent carries - names and counts, never
content.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Mapping
from typing import Any
from urllib.parse import SplitResult, urlsplit, urlunsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from asf.agents._shared.security import redact_text, scan_secrets
from asf.api.service.map_closure import close_unknown_spans
from asf.api.service.map_hub import MapHub, active_map_hub
from asf.common.constants.map_delivery import TERMINAL_MAP_RUN_STATUSES
from asf.common.map_delivery import map_delivery_stats

__all__ = ["register_map_routes"]

_POLL_SECONDS = 0.25
_HEARTBEAT_POLLS = 60
_MAX_CHANGE_REQUEST_DIGITS = 18
_MAX_REPOSITORY_URL_CHARS = 2048
_REPOSITORY_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")
_HOSTNAME = re.compile(r"[a-z0-9.-]+")


def _run_status(service: Any, run_id: str) -> str | None:
    view = service.get_workflow(run_id)
    if view is None:
        return None
    status = view.get("status")
    return status if isinstance(status, str) else None


def _hosting_link(service: Any, run_id: str) -> dict[str, str] | None:
    """The run's change-request link from its stored step results.

    The public workflow view deliberately omits step outputs, so this
    reads the run record's results directly (same package, read-only).
    Only the URL and the PR/MR number are exposed - never the rest of
    the hosting output - and anything unexpected yields None, which
    the dashboard renders as "no link".
    """
    runs = getattr(service, "_runs", None)
    if not callable(runs):
        return None
    try:
        records = runs()
    except Exception:
        return None
    run = next((item for item in records if getattr(item, "id", None) == run_id), None)
    if run is None:
        return None
    repository = _trusted_repository(service, run)
    if repository is None:
        return None
    link: dict[str, str] | None = None
    for result in getattr(run, "results", None) or []:
        link = _change_request_link(getattr(result, "output", None), repository) or link
    return link


def _trusted_repository(service: Any, run: Any) -> tuple[str, str] | None:
    profiles = getattr(service, "_project_profiles", None)
    if not isinstance(profiles, Mapping):
        return None
    profile = profiles.get(getattr(run, "project_id", None))
    if not isinstance(profile, Mapping):
        return None
    repository = profile.get("repository")
    if not isinstance(repository, Mapping):
        return None
    provider, url = repository.get("provider"), repository.get("url")
    if not isinstance(provider, str) or not isinstance(url, str):
        return None
    return _repository_base(provider.lower(), url)


def _change_request_link(output: Any, repository: tuple[str, str]) -> dict[str, str] | None:
    if not isinstance(output, Mapping):
        return None
    ref = output.get("changeRequest")
    if not isinstance(ref, Mapping):
        return None
    number = ref.get("id")
    if isinstance(number, bool) or not isinstance(number, (str, int)):
        return None
    number = str(number)
    if not number.isascii() or not number.isdecimal() or len(number) > _MAX_CHANGE_REQUEST_DIGITS:
        return None
    if int(number) < 1:
        return None
    base, provider = repository
    path = "pull" if provider == "github" else "-/merge_requests"
    return {"url": f"{base}/{path}/{number}", "number": number}


def _repository_base(provider: str, url: str) -> tuple[str, str] | None:
    if provider not in ("github", "gitlab") or len(url) > _MAX_REPOSITORY_URL_CHARS:
        return None
    try:
        parts = urlsplit(url)
        if scan_secrets(url, "map") or redact_text(url) != url:
            return None
    except Exception:
        return None
    origin = _repository_origin(parts)
    path = _repository_path(provider, parts.path)
    if origin is None or path is None:
        return None
    return origin + path, provider


def _repository_origin(parts: SplitResult) -> str | None:
    host = parts.hostname
    if parts.scheme not in ("https", "http") or not host:
        return None
    if host != "::1" and (len(host) > 253 or not _HOSTNAME.fullmatch(host)):
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    netloc = "[::1]" if host == "::1" else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parts.scheme, netloc, "", "", ""))


def _repository_path(provider: str, path: str) -> str | None:
    segments = path.strip("/").removesuffix(".git").split("/")
    if len(segments) < 2 or (provider == "github" and len(segments) != 2):
        return None
    invalid = any(
        segment in ("", ".", "..") or not _REPOSITORY_SEGMENT.fullmatch(segment)
        for segment in segments
    )
    if invalid:
        return None
    return "/" + "/".join(segments)


def _snapshot_payload(service: Any, hub: MapHub, run_id: str) -> dict[str, Any] | None:
    status = _run_status(service, run_id)
    if status is None and not hub.has_run(run_id):
        return None
    events, _ = hub.snapshot(run_id)
    if status in TERMINAL_MAP_RUN_STATUSES:
        events = close_unknown_spans(events)
    dropped, protected, paused = map_delivery_stats(run_id, hub)
    return {
        "runId": run_id,
        "status": status or "UNKNOWN",
        "tracked": hub.has_run(run_id),
        "partial": hub.is_partial(run_id),
        "reason": hub.rejection_reason(run_id),
        "budget": hub.budget(run_id),
        "counters": hub.counters(run_id),
        "hosting": _hosting_link(service, run_id),
        "events": [event.to_contract() for event in events],
        "droppedEvents": dropped,
        "droppedProtectedEvents": protected,
        "telemetryPaused": paused,
    }


async def _stream(service: Any, hub: MapHub, run_id: str, request: Request) -> AsyncIterator[str]:
    events, cursor = hub.snapshot(run_id)
    for event in events:
        yield f"data: {json.dumps(event.to_contract())}\n\n"
    idle_polls = 0
    while True:
        if await request.is_disconnected():
            return
        fresh, cursor = hub.snapshot(run_id, since=cursor)
        for event in fresh:
            yield f"data: {json.dumps(event.to_contract())}\n\n"
        if fresh:
            idle_polls = 0
        else:
            idle_polls += 1
            if idle_polls >= _HEARTBEAT_POLLS:
                idle_polls = 0
                yield ": heartbeat\n\n"
        await asyncio.sleep(_POLL_SECONDS)


def register_map_routes(app: FastAPI, service: Any) -> FastAPI:
    """Adds the map endpoints when a hub is active; returns the app."""
    hub = active_map_hub()
    if hub is None:
        return app

    @app.get("/map/snapshot")
    async def map_snapshot(runId: str) -> Any:
        payload = _snapshot_payload(service, hub, runId)
        if payload is None:
            return JSONResponse(status_code=404, content={"detail": "Run not found"})
        return payload

    @app.get("/map/events")
    async def map_events(runId: str, request: Request) -> StreamingResponse:
        return StreamingResponse(
            _stream(service, hub, runId, request),
            media_type="text/event-stream",
        )

    return app
