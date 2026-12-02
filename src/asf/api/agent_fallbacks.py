"""Trusted backend fallback model allowlists per agent."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from asf.api.model_ids import checked_model_id, normalize_stored_model_id
from asf.api.providers import MODEL_AGENTS, agent_key
from asf.contracts.models import ModelRequest
from asf.models.errors import ModelGatewayError

MAX_FALLBACKS_PER_AGENT = 5


def load_agent_fallbacks(raw: Any, *, strict: bool = False) -> dict[str, tuple[str, ...]]:
    """Stored/API per-agent fallback allowlist; unique, bounded, validated model IDs."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        if strict:
            raise ValueError("agentFallbacks must be an object keyed by agent")
        return {}
    cleaned: dict[str, tuple[str, ...]] = {}
    for key, value in raw.items():
        name = agent_key(key)
        if name is None or not isinstance(value, list):
            if strict:
                raise ValueError(f"Invalid agentFallbacks entry for {key!r}")
            continue
        models = _clean_fallback_list(name, value, strict=strict)
        if models:
            cleaned[name] = models
    return cleaned


def _clean_fallback_list(name: str, items: list[Any], *, strict: bool) -> tuple[str, ...]:
    seen: list[str] = []
    for item in items:
        if not isinstance(item, str):
            if strict:
                raise ValueError(f"agentFallbacks.{name} entries must be strings")
            continue
        model = (
            checked_model_id(f"agentFallbacks.{name}", item)
            if strict
            else normalize_stored_model_id(f"agentFallbacks.{name}", item)
        )
        if model and model not in seen:
            seen.append(model)
    if strict and len(seen) > MAX_FALLBACKS_PER_AGENT:
        raise ValueError(f"agentFallbacks.{name} may list at most {MAX_FALLBACKS_PER_AGENT} models")
    return tuple(seen[:MAX_FALLBACKS_PER_AGENT])


def validate_authorized_fallback(
    fallback: Any,
    key: str | None,
    allowlist: tuple[str, ...],
) -> str:
    """Validate an explicit fallback model against syntax and the agent's trusted allowlist."""
    if not isinstance(fallback, str) or not fallback.strip() or key not in MODEL_AGENTS:
        raise ValueError("Unauthorized fallback model selection")
    model = checked_model_id("fallbackModel", fallback)
    if model not in allowlist:
        raise ValueError(f"Fallback model '{model}' is not authorized for agent '{key}'")
    return model


def route_model_request(
    settings: Any, request: ModelRequest, key: str | None
) -> tuple[str, ModelRequest]:
    """Resolve ordinary settings model or an authorized explicit fallback model."""
    fallback = request.metadata.get("authorizedFallbackModel")
    if fallback is not None:
        allowlist = settings._agent_fallbacks.get(key or "", ())
        try:
            model = validate_authorized_fallback(fallback, key, allowlist)
        except ValueError as exc:
            raise ModelGatewayError("LLM_BAD_REQUEST", str(exc)) from None
        cleaned = {k: v for k, v in request.metadata.items() if k != "authorizedFallbackModel"}
        return model, request.model_copy(update={"model": model, "metadata": cleaned})
    model = settings.effective_model(key, request.metadata.get("modelTier")).strip()
    if model:
        return model, request.model_copy(update={"model": model})
    return model, request
