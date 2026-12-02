"""Tests for promptStyle settings, tool-calling guardrails, and timeout warnings (T005)."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.agent_connections import (
    CleanContext,
    clean_connections,
    connection_warnings,
)
from asf.api.llm_profiles import LlmProfiles
from asf.api.llm_routes import _connection


def test_llm_profiles_persists_prompt_style_and_guards_tool_agents(tmp_path: Path) -> None:
    store = LlmProfiles(tmp_path / "llm-profiles.json")
    std = store.save("std", {"provider": "openai", "model": "gpt-4o", "apiKey": "k1"})
    assert std["promptStyle"] == "standard"

    muse = store.save(
        "muse",
        {
            "provider": "custom",
            "baseUrl": "http://localhost:8000/v1",
            "model": "muse",
            "apiKey": "k2",
            "promptStyle": "conversational",
        },
    )
    assert muse["promptStyle"] == "conversational"

    with pytest.raises(ValueError, match="promptStyle"):
        store.save("bad", {"provider": "openai", "model": "gpt-4o", "promptStyle": "xml"})

    # Reload from disk preserves promptStyle
    reloaded = LlmProfiles(tmp_path / "llm-profiles.json")
    assert reloaded.find("muse")["promptStyle"] == "conversational"

    # Text-only agents allowed; tool-calling agents blocked
    reloaded.assign("spec", "muse")
    reloaded.assign("plan", "muse")
    reloaded.assign("review", "muse")
    for tool_agent in ("implement", "test", "fix"):
        with pytest.raises(ValueError, match="tool"):
            reloaded.assign(tool_agent, "muse")


def test_agent_connections_prompt_style_and_timeout_warnings() -> None:
    ctx = CleanContext(
        existing={},
        known_agents={"spec", "plan", "implement", "test", "fix"},
        providers={"openai", "custom"},
        key_of=lambda k: str(k) if k in {"spec", "plan", "implement", "test", "fix"} else None,
    )
    cleaned = clean_connections(
        {
            "spec": {
                "provider": "custom",
                "baseUrl": "http://localhost:8000/v1",
                "promptStyle": "conversational",
                "timeoutSeconds": 90,
            }
        },
        ctx,
    )
    assert cleaned["spec"]["promptStyle"] == "conversational"
    warnings = connection_warnings(cleaned["spec"])
    assert any("120" in w or "180" in w for w in warnings)

    assert connection_warnings({"promptStyle": "conversational", "timeoutSeconds": 180}) == []
    assert connection_warnings({"promptStyle": "conversational", "timeoutSeconds": None}) == []

    with pytest.raises(ValueError, match="tool"):
        clean_connections(
            {
                "implement": {
                    "provider": "custom",
                    "baseUrl": "http://localhost:8000/v1",
                    "promptStyle": "conversational",
                }
            },
            ctx,
        )

    assert (
        _connection(
            {
                "provider": "custom",
                "baseUrl": "http://localhost:8000/v1",
                "apiKey": "k",
                "promptStyle": "conversational",
            }
        )["promptStyle"]
        == "conversational"
    )
