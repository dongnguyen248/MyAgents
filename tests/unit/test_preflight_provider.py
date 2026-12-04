"""Provider preflight: which endpoint it checks, and how hard it tries.

The escalation these tests pin down: a run was stopped before any agent
ran because preflight checked the *shared* ``baseUrl`` (an old local
proxy) while the agent that was about to run had its own, live, profile.
"""

from __future__ import annotations

from typing import Any

import pytest

from asf.orchestrator import preflight_port
from asf.orchestrator.preflight_port import (
    PreflightRequest,
    _check_provider,
    _resolve_base_url,
)


class _Settings:
    """ModelSettings stand-in: shared settings plus per-agent overrides."""

    def __init__(self, shared: dict[str, Any], by_agent: dict[str, dict[str, Any]]) -> None:
        self._shared = shared
        self._by_agent = by_agent
        self.asked: list[str] = []

    def current(self) -> dict[str, Any]:
        return dict(self._shared)

    def effective_settings(self, agent: str | None = None) -> dict[str, Any]:
        self.asked.append(str(agent))
        return dict(self._by_agent.get(str(agent), self._shared))


def _request(**overrides: Any) -> PreflightRequest:
    payload: dict[str, Any] = {
        "run_id": "run-1",
        "project_id": "proj",
        "project_profile": {},
        "test_commands": (),
    }
    payload.update(overrides)
    return PreflightRequest(**payload)


def test_the_first_agents_own_profile_beats_a_stale_shared_base_url() -> None:
    settings = _Settings(
        shared={"provider": "custom", "baseUrl": "http://127.0.0.1:18610"},
        by_agent={"spec": {"provider": "custom", "baseUrl": "http://127.0.0.1:8045"}},
    )
    assert _resolve_base_url(_request(model_agent="spec"), settings) == "http://127.0.0.1:8045"
    assert settings.asked == ["spec"]


def test_without_an_agent_the_shared_base_url_is_used() -> None:
    settings = _Settings(
        shared={"provider": "custom", "baseUrl": "http://127.0.0.1:18610"},
        by_agent={"spec": {"provider": "custom", "baseUrl": "http://127.0.0.1:8045"}},
    )
    assert _resolve_base_url(_request(), settings) == "http://127.0.0.1:18610"


def test_settings_without_effective_settings_still_resolve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Legacy:
        def current(self) -> dict[str, Any]:
            return {"provider": "custom", "baseUrl": "http://127.0.0.1:8045"}

    request = _request(model_agent="spec")
    assert _resolve_base_url(request, _Legacy()) == "http://127.0.0.1:8045"


def test_check_provider_retries_until_the_provider_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preflight_port, "_PROVIDER_RETRY_DELAYS", (0.0, 0.0))
    attempts: list[str] = []

    def _connect(host: str, port: int, timeout: float | None = None) -> OSError | None:
        attempts.append(f"{host}:{port}")
        return OSError("Connection refused") if len(attempts) < 3 else None

    monkeypatch.setattr(preflight_port, "_connect", _connect)
    result = _check_provider("http://127.0.0.1:8045/v1")
    assert result.ok is True
    assert len(attempts) == 3


def test_check_provider_reports_every_attempt_before_it_escalates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preflight_port, "_PROVIDER_RETRY_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(
        preflight_port,
        "_connect",
        lambda host, port, timeout=None: OSError("Connection refused"),
    )
    result = _check_provider("http://127.0.0.1:18610/v1")
    assert result.ok is False
    assert result.reason == "PROVIDER_UNREACHABLE"
    assert result.host_port == "127.0.0.1:18610"
    assert "unreachable at 127.0.0.1:18610" in result.message
    assert "3 attempts" in result.message
    assert "Connection refused" in result.message
    assert result.suggested_actions
