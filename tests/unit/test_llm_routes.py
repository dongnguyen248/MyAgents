"""The /llm endpoints the dashboard's LLM page talks to."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from asf.api import llm_routes
from asf.api.llm_profiles import LlmProfiles
from asf.api.llm_routes import llm_router

SETTINGS: dict[str, Any] = {
    "provider": "custom",
    "model": "muse-chat",
    "baseUrl": "http://127.0.0.1:18610/v1",
    "agentModels": {"plan": "muse-chat"},
    "agentConnections": {},
}

PROFILE = {
    "name": "Local muse2api",
    "provider": "custom",
    "baseUrl": "http://127.0.0.1:18610/v1",
    "model": "muse-chat",
    "apiKey": "sk-local-4321",
}


class _StubService:
    """Only what the routes ask a service for."""

    def __init__(self) -> None:
        self._llm_profiles: LlmProfiles | None = LlmProfiles()
        self.settings = dict(SETTINGS)
        self.updates: list[dict[str, Any]] = []

    def get_model_settings(self) -> dict[str, Any]:
        return dict(self.settings)

    def update_model_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.updates.append(payload)
        return dict(self.settings)

    def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        if not agent_id.startswith("agent-"):
            return None
        return {"id": agent_id, "type": agent_id.removeprefix("agent-")}


@pytest.fixture()
def service() -> _StubService:
    return _StubService()


@pytest.fixture()
def client(service: _StubService) -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(llm_router(service))
    yield TestClient(app)


def test_a_profile_is_saved_without_its_key(client: TestClient) -> None:
    response = client.put("/llm/profiles/local-proxy", json=PROFILE)
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "Local muse2api"
    assert body["keyConfigured"] is True
    assert "apiKey" not in body
    listed = client.get("/llm/profiles").json()
    assert [profile["id"] for profile in listed] == ["local-proxy"]


def test_an_invalid_profile_is_a_422_with_the_reason(client: TestClient) -> None:
    response = client.put("/llm/profiles/p", json={"provider": "custom", "model": "m"})
    assert response.status_code == 422
    assert "base URL" in response.json()["detail"]


def test_loading_models_caches_them_on_the_profile(
    client: TestClient, service: _StubService, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def fake_list(provider: str, base_url: str, api_key: str, **_: Any) -> list[str]:
        seen.update(provider=provider, base_url=base_url, api_key=api_key)
        return ["muse-chat", "muse-spark"]

    monkeypatch.setattr(llm_routes, "list_models", fake_list)
    client.put("/llm/profiles/local-proxy", json=PROFILE)
    response = client.post(
        "/llm/models",
        json={"provider": "custom", "baseUrl": PROFILE["baseUrl"], "profileId": "local-proxy"},
    )
    assert response.json() == ["muse-chat", "muse-spark"]
    # The typed key was left blank, so the stored one was used.
    assert seen["api_key"] == "sk-local-4321"
    profiles = client.get("/llm/profiles").json()
    assert profiles[0]["models"] == ["muse-chat", "muse-spark"]


def test_a_typed_key_wins_over_the_stored_one(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys: list[str] = []
    monkeypatch.setattr(
        llm_routes,
        "list_models",
        lambda provider, base_url, api_key, **_: keys.append(api_key) or ["m"],
    )
    client.put("/llm/profiles/p", json=PROFILE)
    client.post(
        "/llm/models", json={"provider": "custom", "baseUrl": "http://x/v1", "apiKey": "sk-typed"}
    )
    assert keys == ["sk-typed"]


def test_a_catalogue_failure_is_a_422_with_the_provider_message(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_: Any, **__: Any) -> list[str]:
        raise llm_routes.ModelCatalogueError("proxy answered 401: bad key")

    monkeypatch.setattr(llm_routes, "list_models", explode)
    response = client.post("/llm/models", json={"provider": "custom", "baseUrl": "http://x/v1"})
    assert response.status_code == 422
    assert "401" in response.json()["detail"]


def test_testing_a_scripted_profile_needs_no_endpoint(client: TestClient) -> None:
    client.put("/llm/profiles/demo", json={"provider": "scripted"})
    body = client.post("/llm/profiles/demo/test").json()
    assert body["ok"] is True and "Scripted" in body["message"]


def test_a_profile_without_a_model_fails_its_test(client: TestClient) -> None:
    client.put("/llm/profiles/p", json={"provider": "custom", "baseUrl": "http://x/v1"})
    body = client.post("/llm/profiles/p/test").json()
    assert body == {"ok": False, "message": "No model selected for this profile."}


def test_testing_an_unknown_profile_is_a_404(client: TestClient) -> None:
    assert client.post("/llm/profiles/nope/test").status_code == 404


def test_assigning_an_agent_writes_its_endpoint_into_the_settings(
    client: TestClient, service: _StubService
) -> None:
    client.put("/llm/profiles/local-proxy", json=PROFILE)
    response = client.put("/agents/agent-spec/llm", json={"profileId": "local-proxy"})
    assert response.status_code == 200
    assert response.json()["id"] == "agent-spec"
    payload = service.updates[-1]
    assert payload["agentConnections"] == {
        "spec": {
            "provider": "custom",
            "baseUrl": PROFILE["baseUrl"],
            "apiKey": "sk-local-4321",
        }
    }
    # The per-agent model map is merged, never replaced wholesale.
    assert payload["agentModels"] == {"plan": "muse-chat", "spec": "muse-chat"}
    assert payload["provider"] == SETTINGS["provider"]


def test_unassigning_an_agent_clears_its_override(
    client: TestClient, service: _StubService
) -> None:
    client.put("/llm/profiles/local-proxy", json=PROFILE)
    client.put("/agents/agent-spec/llm", json={"profileId": "local-proxy"})
    client.put("/agents/agent-spec/llm", json={"profileId": None})
    payload = service.updates[-1]
    assert payload["agentConnections"] == {"spec": {}}
    assert payload["agentModels"] == {"plan": "muse-chat"}


def test_deleting_a_profile_clears_the_agents_that_used_it(
    client: TestClient, service: _StubService
) -> None:
    client.put("/llm/profiles/local-proxy", json=PROFILE)
    client.put("/agents/agent-spec/llm", json={"profileId": "local-proxy"})
    assert client.delete("/llm/profiles/local-proxy").status_code == 200
    assert service.updates[-1]["agentConnections"] == {"spec": {}}
    assert client.get("/llm/profiles").json() == []
    assert client.delete("/llm/profiles/local-proxy").status_code == 404


def test_an_unknown_agent_is_a_404_and_a_model_free_agent_a_422(client: TestClient) -> None:
    client.put("/llm/profiles/p", json={"provider": "scripted"})
    assert client.put("/agents/nope/llm", json={"profileId": "p"}).status_code == 404
    refusal = client.put("/agents/agent-test/llm", json={"profileId": "p"})
    assert refusal.status_code == 422
    assert "does not call a model" in refusal.json()["detail"]


def test_without_a_store_the_page_gets_503(service: _StubService) -> None:
    service._llm_profiles = None
    app = FastAPI()
    app.include_router(llm_router(service))
    assert TestClient(app).get("/llm/profiles").status_code == 503


def test_the_first_profile_becomes_the_shared_model_on_a_fresh_install(
    service: _StubService, monkeypatch: pytest.MonkeyPatch
) -> None:
    service.settings = {"provider": "scripted", "model": "", "baseUrl": "", "agentModels": {}}
    app = FastAPI()
    app.include_router(llm_router(service))
    client = TestClient(app)
    client.put("/llm/profiles/local-proxy", json=PROFILE)
    assert service.updates[-1] == {
        "provider": "custom",
        "model": PROFILE["model"],
        "baseUrl": PROFILE["baseUrl"],
        "apiKey": PROFILE["apiKey"],
    }


def test_a_configured_endpoint_is_never_taken_over(
    client: TestClient, service: _StubService
) -> None:
    client.put("/llm/profiles/local-proxy", json=PROFILE)
    assert service.updates == []


def test_loading_models_works_without_a_profile_store(
    service: _StubService, monkeypatch: pytest.MonkeyPatch
) -> None:
    service._llm_profiles = None
    monkeypatch.setattr(llm_routes, "list_models", lambda *_, **__: ["muse-chat"])
    app = FastAPI()
    app.include_router(llm_router(service))
    response = TestClient(app).post(
        "/llm/models", json={"provider": "custom", "baseUrl": "http://x/v1"}
    )
    assert response.json() == ["muse-chat"]


def test_the_assignments_endpoint_lists_agent_types(
    client: TestClient, service: _StubService
) -> None:
    client.put("/llm/profiles/local-proxy", json=PROFILE)
    client.put("/agents/agent-spec/llm", json={"profileId": "local-proxy"})
    assert client.get("/llm/assignments").json() == {"spec": "local-proxy"}


def test_without_a_store_there_are_no_assignments(service: _StubService) -> None:
    service._llm_profiles = None
    app = FastAPI()
    app.include_router(llm_router(service))
    assert TestClient(app).get("/llm/assignments").json() == {}
