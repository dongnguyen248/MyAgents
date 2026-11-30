"""Request bodies of the FastAPI adapter.

Kept beside the routes rather than in ``app.py`` so the route module stays
about routing: the models describe what the dashboard posts.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

__all__ = [
    "BulkRunBody",
    "DecisionBody",
    "ModelSettingsBody",
    "ModelTestBody",
    "RunBody",
    "settings_payload",
]


class DecisionBody(BaseModel):
    decision: str
    comment: str = ""


class RunBody(BaseModel):
    taskId: str
    projectId: str
    inputs: dict[str, Any] | None = None
    context: dict[str, Any] | None = None


class BulkRunBody(BaseModel):
    """Many tasks registered at once; the queue decides what starts first."""

    runs: list[RunBody]


class ModelSettingsBody(BaseModel):
    provider: str
    model: str = ""
    baseUrl: str = ""
    apiKey: str | None = None
    clearKey: bool = False
    agentModels: dict[str, str] | None = None
    agentConnections: dict[str, Any] | None = None


def settings_payload(body: ModelSettingsBody) -> dict[str, Any]:
    """The update() payload for a settings PUT: the shared fields
    always; the key only when one was typed; each per-agent map only
    when present (an empty agentModels still clears the overrides)."""
    payload: dict[str, Any] = {
        "provider": body.provider,
        "model": body.model,
        "baseUrl": body.baseUrl,
        "clearKey": body.clearKey,
    }
    if body.apiKey:
        payload["apiKey"] = body.apiKey
    for field in ("agentModels", "agentConnections"):
        value = getattr(body, field)
        if value is not None:
            payload[field] = value
    return payload


class ModelTestBody(BaseModel):
    agent: str | None = None
