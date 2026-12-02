"""The dashboard's LLM page: profiles, their model lists, assignments.

Three questions the page asks, and where the answers come from:

- ``GET /llm/profiles`` — the named endpoints (:class:`LlmProfiles`).
- ``POST /llm/models`` — which model ids an endpoint reports. The key is
  the one typed in the dialog, else the one stored on the profile, else
  the shared settings' key, so "load models" works before the profile is
  saved.
- ``PUT /agents/{id}/llm`` — point one agent at a profile. That is not a
  drawer in this record: it writes the agent's endpoint into the model
  settings (``agentConnections``) and its model into ``agentModels``,
  which is what the routing gateway reads. Deleting a profile or
  unassigning an agent clears both again.

Nothing here decides which provider answers: a profile the operator
saved is used only once an agent is put on it (or the same endpoint is
chosen on the Settings page).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from asf.api.configured_gateway import build_configured_gateway
from asf.api.llm_profiles import LlmProfiles
from asf.api.model_catalogue import ModelCatalogueError, list_models
from asf.api.providers import agent_key
from asf.contracts.map_events import endpoint_label
from asf.contracts.models import ModelMessage, ModelRequest
from asf.integrations.conversational_prompt import validated_prompt_style
from asf.models.errors import ModelGatewayError

__all__ = ["llm_router", "probe_profile", "register_llm_routes"]

logger = logging.getLogger(__name__)

_PROBE_PROMPT = "Answer with the single word OK."

_PROBE_TIMEOUT_SECONDS = 60.0


class ProfileBody(BaseModel):
    """A profile as the dialog sends it; omitted fields keep stored ones."""

    name: str | None = None
    provider: str | None = None
    baseUrl: str | None = None
    model: str | None = None
    models: list[str] | None = None
    apiKey: str | None = None
    clearKey: bool = False
    promptStyle: str | None = None


class ModelsBody(BaseModel):
    provider: str
    baseUrl: str = ""
    apiKey: str | None = None
    profileId: str | None = None


class AssignBody(BaseModel):
    profileId: str | None = None


def _maybe_store(service: Any) -> LlmProfiles | None:
    return getattr(service, "_llm_profiles", None)


def _store(service: Any) -> LlmProfiles:
    value = _maybe_store(service)
    if value is None:
        raise HTTPException(503, "LLM profiles are unavailable")
    return value


def _gateway_settings(profile: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "provider": profile["provider"],
        "baseUrl": profile["baseUrl"],
        "apiKey": profile["apiKey"],
        "model": profile["model"],
        "timeoutSeconds": _PROBE_TIMEOUT_SECONDS,
    }


def probe_profile(profile: Mapping[str, Any]) -> dict[str, Any]:
    """One tiny completion through a profile's endpoint: did it answer?"""
    provider = str(profile["provider"])
    model = str(profile.get("model") or "").strip()
    if provider == "scripted":
        return {
            "ok": True,
            "message": "Scripted provider answers from a fixture — nothing to reach.",
        }
    if not model:
        return {"ok": False, "message": "No model selected for this profile."}
    try:
        gateway = build_configured_gateway(_gateway_settings(profile))
    except ValueError as error:
        return {"ok": False, "message": str(error)}
    if gateway is None:
        return {"ok": False, "message": f"Provider '{provider}' has no gateway."}
    request = ModelRequest(
        messages=[ModelMessage(role="user", content=_PROBE_PROMPT)],
        model=model,
    )
    try:
        gateway.complete(request)
    except ModelGatewayError as error:
        return {"ok": False, "message": f"{error.code}: {error}"}
    except OSError as error:
        return {"ok": False, "message": f"Could not reach the endpoint: {error}"}
    endpoint = str(profile.get("baseUrl") or "") or str(profile["provider"])
    return {"ok": True, "message": f"{model} answered from {endpoint_label(endpoint)}."}


def _connection(profile: Mapping[str, Any] | None) -> dict[str, Any]:
    """One agent's connection override; an empty object clears it."""
    if profile is None:
        return {}
    conn: dict[str, Any] = {
        "provider": profile["provider"],
        "baseUrl": profile["baseUrl"],
        "apiKey": profile["apiKey"],
    }
    if validated_prompt_style(profile.get("promptStyle")) == "conversational":
        conn["promptStyle"] = "conversational"
    return conn


def _settings_payload(
    current: Mapping[str, Any],
    changes: Mapping[str, Mapping[str, Any] | None],
) -> dict[str, Any]:
    """The PUT /settings/model payload that points agents at profiles."""
    models = dict(current.get("agentModels") or {})
    connections = {agent: _connection(profile) for agent, profile in changes.items()}
    for agent, profile in changes.items():
        if profile is None or not profile.get("model"):
            models.pop(agent, None)
        else:
            models[agent] = str(profile["model"])
    return {
        "provider": current.get("provider", "scripted"),
        "model": current.get("model", ""),
        "baseUrl": current.get("baseUrl", ""),
        "agentModels": models,
        "agentConnections": connections,
    }


def _apply(service: Any, changes: Mapping[str, Mapping[str, Any] | None]) -> None:
    """Write agent -> profile into the model settings the gateway reads."""
    if not changes:
        return
    current = service.get_model_settings() or {}
    try:
        service.update_model_settings(_settings_payload(current, changes))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


def _adopt(service: Any, profile: Mapping[str, Any]) -> None:
    """On a fresh install, the first complete profile is the shared model.

    Nothing else would use a saved profile: the settings still say
    ``scripted``, so no agent has a real endpoint. Once the operator has
    configured a provider, this steps aside — the shared model and the
    per-agent assignments are theirs to set.
    """
    current = service.get_model_settings() or {}
    if str(current.get("provider") or "scripted") != "scripted" or not profile.get("model"):
        return
    payload = {
        "provider": profile["provider"],
        "model": profile["model"],
        "baseUrl": profile["baseUrl"],
        "apiKey": profile["apiKey"],
    }
    try:
        service.update_model_settings(payload)
    except ValueError as error:
        logger.warning(
            "llm profiles: could not adopt %r as the shared model: %s", profile["id"], error
        )


def _sync(service: Any, store: LlmProfiles, profile_id: str) -> None:
    """Re-apply a saved profile to every agent already on it."""
    profile = store.find(profile_id)
    if profile is None:
        return
    assigned = store.agents_on(profile_id)
    if assigned:
        _apply(service, dict.fromkeys(assigned, profile))
    _adopt(service, profile)


def _load_models(service: Any, body: ModelsBody) -> list[str]:
    """List an endpoint's models; the key may come from a stored profile."""
    store = _maybe_store(service)
    saved = store.find(body.profileId or "") if store is not None else None
    key = (body.apiKey or "").strip() or str((saved or {}).get("apiKey") or "")
    try:
        models = list_models(body.provider, body.baseUrl.strip(), key)
    except ModelCatalogueError as error:
        raise HTTPException(422, str(error)) from error
    if store is not None and body.profileId:
        store.note_models(body.profileId, models)
    return models


def _register_profiles(router: APIRouter, service: Any) -> None:
    @router.get("/llm/profiles")
    def list_profiles() -> list[dict[str, Any]]:
        return _store(service).public()

    @router.put("/llm/profiles/{profile_id}")
    def save_profile(profile_id: str, body: ProfileBody) -> dict[str, Any]:
        store = _store(service)
        try:
            saved = store.save(profile_id, body.model_dump(exclude_none=True))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        _sync(service, store, saved["id"])
        return saved

    @router.delete("/llm/profiles/{profile_id}")
    def delete_profile(profile_id: str) -> dict[str, bool]:
        store = _store(service)
        assigned = store.agents_on(profile_id)
        if not store.delete(profile_id):
            raise HTTPException(404, f"Unknown LLM profile {profile_id!r}")
        _apply(service, dict.fromkeys(assigned))
        return {"ok": True}


def _register_probe(router: APIRouter, service: Any) -> None:
    @router.post("/llm/profiles/{profile_id}/test")
    def test_profile(profile_id: str) -> dict[str, Any]:
        profile = _store(service).find(profile_id)
        if profile is None:
            raise HTTPException(404, f"Unknown LLM profile {profile_id!r}")
        return probe_profile(profile)


def _register_assignments(router: APIRouter, service: Any) -> None:
    @router.get("/llm/assignments")
    def list_assignments() -> dict[str, str]:
        """Agent type -> profile id, for the pickers on the agent pages."""
        store = _maybe_store(service)
        return store.assignments() if store is not None else {}


def _register_models(router: APIRouter, service: Any) -> None:
    @router.post("/llm/models")
    def load_models(body: ModelsBody) -> list[str]:
        return _load_models(service, body)


def _register_assignment(router: APIRouter, service: Any) -> None:
    @router.put("/agents/{agent_id}/llm")
    def assign_agent(agent_id: str, body: AssignBody) -> Any:
        agent = service.get_agent(agent_id.strip())
        if agent is None:
            raise HTTPException(404, f"Unknown agent {agent_id!r}")
        key = agent_key(agent["type"])
        if key is None:
            raise HTTPException(422, f"Agent {agent_id!r} does not call a model")
        store = _store(service)
        try:
            store.assign(key, body.profileId)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        _apply(service, {key: store.find(body.profileId or "")})
        return service.get_agent(agent_id.strip()) or agent


def register_llm_routes(app: Any, service: Any) -> None:
    """Mount the LLM page's endpoints on the app."""
    app.include_router(llm_router(service))


def llm_router(service: Any) -> APIRouter:
    router = APIRouter()
    _register_profiles(router, service)
    _register_probe(router, service)
    _register_assignments(router, service)
    _register_models(router, service)
    _register_assignment(router, service)
    return router
