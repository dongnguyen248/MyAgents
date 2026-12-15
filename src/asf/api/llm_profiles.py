"""Named model endpoints, managed from the dashboard's LLM page.

One profile is one endpoint plus the model chosen on it: a name, the
provider, an optional base URL, the model id and the API key. Agents
point at a profile, so moving the spec agent to a local proxy is one
choice in the UI rather than an env-var edit.

This record is the *catalogue*. It does not route anything by itself:
assigning a profile writes the agent's endpoint into the model settings
(``agentConnections``) and its model into ``agentModels``, which is what
the routing gateway reads (see :mod:`asf.api.model_settings`). A profile
whose endpoint differs from the shared one must carry its own key; that
rule lives in :mod:`asf.api.agent_connections` and is enforced there.

Keys are write-only like the shared key: omitting ``apiKey`` keeps the
stored one, ``clearKey: true`` drops it, and the public view exposes
only ``keyConfigured`` and a last-4 hint. The file lives in the
backend's data directory (``ASF_LLM_PROFILES_FILE`` overrides it): a
local runtime file, never committed.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from asf.api.model_catalogue import MAX_MODELS
from asf.api.model_ids import checked_model_id
from asf.api.providers import PROVIDERS
from asf.common.constants.paths import LLM_PROFILES_FILENAME
from asf.integrations.conversational_prompt import (
    check_tool_calling_prompt_style,
    validated_prompt_style,
)

__all__ = ["LlmProfiles", "PROFILE_ID", "profile_view"]

logger = logging.getLogger(__name__)

#: Profile ids are client-generated slugs; anything else is rejected so
#: an id can never smuggle a path separator into the store or a URL.
PROFILE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")

_HINT_CHARS = 4


def profile_view(profile: Mapping[str, Any]) -> dict[str, Any]:
    """The public shape of one profile: everything but the key itself."""
    key = str(profile.get("apiKey") or "")
    return {
        "id": profile["id"],
        "name": profile["name"],
        "provider": profile["provider"],
        "baseUrl": profile["baseUrl"],
        "model": profile["model"],
        "models": list(profile.get("models") or []),
        "promptStyle": validated_prompt_style(profile.get("promptStyle")),
        "keyConfigured": bool(key),
        "keyHint": f"…{key[-_HINT_CHARS:]}" if len(key) >= _HINT_CHARS else "",
    }


def _checked_id(profile_id: Any) -> str:
    text = str(profile_id or "").strip()
    if not PROFILE_ID.fullmatch(text):
        raise ValueError(
            f"Invalid profile id {text!r}: use letters, digits, '-' and '_' (up to 64 characters).",
        )
    return text


def _text(
    payload: Mapping[str, Any],
    field: str,
    existing: Mapping[str, Any],
    default: str = "",
) -> str:
    value = payload.get(field)
    if value is None:
        stored = existing.get(field)
        return str(stored) if isinstance(stored, str) else default
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    return value.strip()


def _api_key(payload: Mapping[str, Any], existing: Mapping[str, Any]) -> str:
    """A typed key replaces; an omitted or blank one keeps the stored key."""
    if payload.get("clearKey") is True:
        return ""
    value = payload.get("apiKey")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return str(existing.get("apiKey") or "")


def _models(
    payload: Mapping[str, Any],
    existing: Mapping[str, Any],
    *,
    allow_spaces: bool = False,
) -> list[str]:
    """The dashboard's cache of the ids this endpoint last reported."""
    value = payload.get("models")
    if value is None:
        return list(existing.get("models") or [])
    if not isinstance(value, Sequence) or isinstance(value, str):
        raise ValueError("models must be a list of model ids")
    cleaned: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            raise ValueError("models must be a list of model ids")
        model = checked_model_id("models", entry, allow_spaces=allow_spaces)
        if model and model not in cleaned:
            cleaned.append(model)
    return cleaned[:MAX_MODELS]


def _check_endpoint(profile_id: str, profile: Mapping[str, Any]) -> None:
    base = str(profile["baseUrl"])
    if base and not base.startswith(("http://", "https://")):
        raise ValueError(
            f"Profile {profile_id!r}: the base URL must start with http:// or https://"
        )
    if profile["provider"] == "custom" and not base:
        raise ValueError(f"Profile {profile_id!r}: the custom provider needs a base URL")


def _clean_profile(
    profile_id: str,
    payload: Mapping[str, Any],
    existing: Mapping[str, Any],
) -> dict[str, Any]:
    """One validated profile, merged over what was stored before it."""
    provider = _text(payload, "provider", existing, default="scripted")
    if provider not in PROVIDERS:
        raise ValueError(
            f"Unknown model provider {provider!r}; expected one of {', '.join(PROVIDERS)}",
        )
    allow_spaces = provider == "posco-pgpt"
    profile = {
        "id": profile_id,
        "name": _text(payload, "name", existing, default=provider) or provider,
        "provider": provider,
        "baseUrl": _text(payload, "baseUrl", existing),
        "model": checked_model_id(
            f"profile {profile_id} model",
            _text(payload, "model", existing),
            allow_spaces=allow_spaces,
        ),
        "apiKey": _api_key(payload, existing),
        "models": _models(payload, existing, allow_spaces=allow_spaces),
        "promptStyle": validated_prompt_style(
            payload.get("promptStyle", existing.get("promptStyle"))
        ),
    }
    _check_endpoint(profile_id, profile)
    return profile


class LlmProfiles:
    """The named profiles, and which agent runs on which of them."""

    @classmethod
    def at(cls, data_dir: Path) -> LlmProfiles:
        """The store beside the model settings, honouring the env override."""
        override = os.environ.get("ASF_LLM_PROFILES_FILE")
        return cls(Path(override) if override else data_dir / LLM_PROFILES_FILENAME)

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._profiles: dict[str, dict[str, Any]] = {}
        self._agents: dict[str, str] = {}
        self._load()

    def public(self) -> list[dict[str, Any]]:
        return [profile_view(profile) for profile in self._profiles.values()]

    def find(self, profile_id: str) -> dict[str, Any] | None:
        """The stored profile, key included; for routing, never for a view."""
        profile = self._profiles.get(str(profile_id))
        return dict(profile) if profile is not None else None

    def assignments(self) -> dict[str, str]:
        """Every agent type -> profile id, as the pickers show them."""
        return dict(self._agents)

    def profile_of_agent(self, agent: str) -> str | None:
        return self._agents.get(str(agent))

    def agents_on(self, profile_id: str) -> list[str]:
        return [agent for agent, assigned in self._agents.items() if assigned == profile_id]

    def save(self, profile_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        checked = _checked_id(profile_id)
        profile = _clean_profile(checked, payload, self._profiles.get(checked, {}))
        self._profiles[checked] = profile
        self._persist()
        return profile_view(profile)

    def delete(self, profile_id: str) -> bool:
        if self._profiles.pop(str(profile_id), None) is None:
            return False
        for agent in self.agents_on(str(profile_id)):
            self._agents.pop(agent, None)
        self._persist()
        return True

    def assign(self, agent: str, profile_id: str | None) -> None:
        """Point one agent at a profile; None (or '') unassigns it."""
        if not profile_id:
            self._agents.pop(str(agent), None)
        elif profile_id in self._profiles:
            profile = self._profiles[profile_id]
            check_tool_calling_prompt_style(agent, profile.get("promptStyle"))
            self._agents[str(agent)] = str(profile_id)
        else:
            raise ValueError(f"Unknown LLM profile {profile_id!r}")
        self._persist()

    def note_models(self, profile_id: str, models: Sequence[str]) -> dict[str, Any] | None:
        """Cache the ids an endpoint reported, so the page can prefill."""
        profile = self._profiles.get(str(profile_id))
        if profile is None:
            return None
        profile["models"] = _models({"models": list(models)}, profile)
        self._persist()
        return profile_view(profile)

    def _load(self) -> None:
        if self._path is None or not self._path.is_file():
            return
        try:
            stored = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("llm profiles: %s is unreadable; starting empty", self._path)
            return
        if not isinstance(stored, Mapping):
            return
        self._load_profiles(stored.get("profiles"))
        self._load_assignments(stored.get("agentProfiles"))

    def _load_profiles(self, raw: Any) -> None:
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, Mapping):
                continue
            try:
                profile = _clean_profile(_checked_id(entry.get("id")), entry, {})
            except ValueError as error:
                logger.warning("llm profiles: skipping a bad stored entry: %s", error)
                continue
            self._profiles[profile["id"]] = profile

    def _load_assignments(self, raw: Any) -> None:
        for agent, profile_id in (raw or {}).items() if isinstance(raw, Mapping) else []:
            if profile_id in self._profiles:
                self._agents[str(agent)] = str(profile_id)

    def _persist(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        record = {"profiles": list(self._profiles.values()), "agentProfiles": dict(self._agents)}
        self._path.write_text(json.dumps(record, indent=2), encoding="utf-8")
