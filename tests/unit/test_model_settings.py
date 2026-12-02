"""Model provider settings: store, gateway factory, routing gateway."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.model_settings import (
    ModelSettings,
    SettingsRoutingGateway,
    build_configured_gateway,
)
from asf.contracts.models import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelUsage,
)
from asf.integrations.openai_compatible import OpenAICompatibleGateway
from asf.models.errors import ModelGatewayError


def _request(model: str | None = None) -> ModelRequest:
    return ModelRequest(
        messages=[ModelMessage(role="user", content="hi")],
        model=model,
    )


def _response(content: str, model: str = "m") -> ModelResponse:
    return ModelResponse(
        content=content,
        model=model,
        usage=ModelUsage(prompt_tokens=1, completion_tokens=1),
        finish_reason="stop",
    )


class RecordingGateway:
    def __init__(self, content: str = "real") -> None:
        self.content = content
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return _response(self.content, request.model or "m")


# ---------------------------------------------------------------------------
# store
# ---------------------------------------------------------------------------


def test_defaults_and_public_view_hide_the_key(tmp_path: Path):
    settings = ModelSettings(tmp_path / "model-settings.json")
    assert settings.public() == {
        "provider": "scripted",
        "model": "",
        "baseUrl": "",
        "agentModels": {},
        "agentConnections": {},
        "keyConfigured": False,
        "keyHint": "",
    }
    view = settings.update(
        {
            "provider": "gemini",
            "model": "gemini-x",
            "apiKey": "AIza-secret-1234",
        }
    )
    assert view["keyConfigured"] is True
    assert view["keyHint"] == "…1234"
    assert "apiKey" not in view
    assert "AIza" not in json.dumps(view)


def test_key_keep_replace_clear_and_persistence(tmp_path: Path):
    path = tmp_path / "model-settings.json"
    settings = ModelSettings(path)
    settings.update({"provider": "openai", "model": "gpt-x", "apiKey": "sk-1111"})
    # Absent apiKey keeps the stored one.
    settings.update({"provider": "openai", "model": "gpt-y"})
    assert settings.current()["apiKey"] == "sk-1111"
    # A new key replaces it.
    settings.update({"provider": "openai", "model": "gpt-y", "apiKey": "sk-2222"})
    assert settings.current()["apiKey"] == "sk-2222"
    # Reloaded from disk.
    assert ModelSettings(path).current()["apiKey"] == "sk-2222"
    # clearKey removes it.
    settings.update({"provider": "openai", "model": "gpt-y", "clearKey": True})
    assert settings.current()["apiKey"] == ""
    assert settings.public()["keyConfigured"] is False


def test_update_validation(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    with pytest.raises(ValueError, match="Unknown model provider"):
        settings.update({"provider": "wat"})
    with pytest.raises(ValueError, match="model name is required"):
        settings.update({"provider": "gemini", "model": ""})
    with pytest.raises(ValueError, match="base URL"):
        settings.update({"provider": "custom", "model": "m", "baseUrl": ""})
    updated = settings.update(
        {
            "provider": "custom",
            "model": "m",
            "baseUrl": "https://x/v1",
        }
    )
    assert updated["provider"] == "custom"


# ---------------------------------------------------------------------------
# factory + connection test
# ---------------------------------------------------------------------------


def test_factory_scripted_none_and_missing_key():
    assert build_configured_gateway({"provider": "scripted"}) is None
    with pytest.raises(ValueError, match="No API key stored"):
        build_configured_gateway({"provider": "openai", "model": "gpt-x"})


def test_factory_builds_openai_compatible_with_default_base():
    gateway = build_configured_gateway(
        {
            "provider": "github-models",
            "model": "openai/gpt-4o",
            "apiKey": "ghp_x",
            "baseUrl": "",
        }
    )
    assert isinstance(gateway, OpenAICompatibleGateway)


class _MetaRecordingTransport:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def post(self, url, *, headers, body, timeout_seconds):  # noqa: ANN001, ANN202
        self.urls.append(url)
        payload = {
            "model": "muse-spark-1.3",
            "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        return 200, {}, json.dumps(payload).encode()


def test_factory_meta_preset_targets_meta_model_api():
    transport = _MetaRecordingTransport()
    gateway = build_configured_gateway(
        {
            "provider": "meta",
            "model": "muse-spark-1.3",
            "apiKey": "meta-key",
            "baseUrl": "",
        },
        transport,
    )
    assert isinstance(gateway, OpenAICompatibleGateway)
    response = gateway.complete(_request())
    assert response.content == "hi"
    assert transport.urls == ["https://api.meta.ai/v1/chat/completions"]


class _OkTransport:
    def post(self, url, *, headers, body, timeout_seconds):  # noqa: ANN001, ANN202
        payload = {
            "model": "gpt-x",
            "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        }
        return 200, {}, json.dumps(payload).encode()


def test_connection_test_paths(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    scripted = settings.test()
    assert scripted["ok"] is True

    settings.update({"provider": "openai", "model": "gpt-x"})
    missing = settings.test()
    assert missing["ok"] is False
    assert "No API key stored" in missing["message"]

    settings.update({"provider": "openai", "model": "gpt-x", "apiKey": "sk-1"})
    ok = settings.test(_OkTransport())
    assert ok["ok"] is True
    assert "gpt-x" in ok["message"]
    # The success copy states what the tiny probe actually proves.
    assert "reachability and the model id only" in ok["message"]
    assert "a full agent request can still be rejected" in ok["message"]


# ---------------------------------------------------------------------------
# routing gateway
# ---------------------------------------------------------------------------


def test_router_falls_back_when_scripted(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    fallback = RecordingGateway("scripted")
    router = SettingsRoutingGateway(settings, fallback)
    assert router.complete(_request()).content == "scripted"


def test_router_delegates_and_pins_the_configured_model(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    settings.update(
        {
            "provider": "openai",
            "model": "gpt-real",
            "apiKey": "sk-1",
        }
    )
    real = RecordingGateway("real-answer")
    router = SettingsRoutingGateway(
        settings,
        RecordingGateway("scripted"),
        gateway_factory=lambda s, t: real,
    )
    response = router.complete(_request(model="agent-pinned"))
    assert response.content == "real-answer"
    assert real.requests[0].model == "gpt-real"  # settings model wins


class _FailingGateway:
    def complete(self, request: ModelRequest) -> ModelResponse:
        raise ModelGatewayError(
            "LLM_INVALID_RESPONSE",
            "Model provider error (HTTP 400): nope",
        )


def test_router_logs_the_model_sent_on_provider_failure(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
    settings = ModelSettings(tmp_path / "s.json")
    settings.update(
        {
            "provider": "openai",
            "model": "gpt-real",
            "apiKey": "sk-1",
        }
    )
    router = SettingsRoutingGateway(
        settings,
        RecordingGateway("scripted"),
        gateway_factory=lambda s, t: _FailingGateway(),
    )
    with (
        caplog.at_level(logging.WARNING, logger="asf.api.model_settings"),
        pytest.raises(ModelGatewayError),
    ):
        router.complete(_request())
    assert "gpt-real" in caplog.text
    assert "HTTP 400" in caplog.text


# ---------------------------------------------------------------------------
# per-agent model overrides
# ---------------------------------------------------------------------------


def test_per_agent_overrides_store_validate_and_persist(tmp_path: Path):
    path = tmp_path / "s.json"
    settings = ModelSettings(path)
    view = settings.update(
        {
            "provider": "custom",
            "model": "shared-m",
            "baseUrl": "https://x/v1",
            "apiKey": "k-1",
            "agentModels": {
                "implement": " code-m ",
                "agent-spec": "spec-m",
                "fix": "",
            },
        }
    )
    # Values are trimmed, blanks drop out, agent- ids normalize.
    assert view["agentModels"] == {"implement": "code-m", "spec": "spec-m"}
    assert settings.effective_model("implement") == "code-m"
    assert settings.effective_model("agent-spec") == "spec-m"
    assert settings.effective_model("plan") == "shared-m"
    assert settings.effective_model(None) == "shared-m"
    # Persisted beside the other settings and reloaded.
    assert ModelSettings(path).agent_models() == {
        "implement": "code-m",
        "spec": "spec-m",
    }
    # A later update replaces the whole map (the dashboard sends it all).
    settings.update(
        {
            "provider": "custom",
            "model": "shared-m",
            "baseUrl": "https://x/v1",
            "agentModels": {"review": "rev-m"},
        }
    )
    assert settings.agent_models() == {"review": "rev-m"}
    # The Test agent has no model to override; unknown agents are errors.
    with pytest.raises(ValueError, match="Unknown agent"):
        settings.update({"agentModels": {"test": "m"}})
    with pytest.raises(ValueError, match="Unknown agent"):
        settings.update({"agentModels": {"nope": "m"}})
    with pytest.raises(ValueError, match="must be an object"):
        settings.update({"agentModels": "implement=m"})


def test_router_pins_per_agent_models(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    settings.update(
        {
            "provider": "openai",
            "model": "gpt-shared",
            "apiKey": "sk-1",
            "agentModels": {"implement": "gpt-code", "review": "gpt-review"},
        }
    )
    real = RecordingGateway("real-answer")
    router = SettingsRoutingGateway(
        settings,
        RecordingGateway("scripted"),
        gateway_factory=lambda s, t: real,
    )

    def call(agent_id: str | None) -> str | None:
        metadata = {"agentId": agent_id} if agent_id else {}
        return router.complete(
            ModelRequest(
                messages=[ModelMessage(role="user", content="hi")],
                metadata=metadata,
            )
        ).model

    assert call("agent-implement") == "gpt-code"
    assert call("agent-review") == "gpt-review"
    assert call("agent-spec") == "gpt-shared"  # no override -> shared
    assert call(None) == "gpt-shared"  # unattributed -> shared
    assert call("agent-test") == "gpt-shared"  # test never overrides


def test_complex_tier_upgrades_every_agent_to_the_shared_model(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    settings.update(
        {
            "provider": "openai",
            "model": "gpt-shared",
            "apiKey": "sk-1",
            "agentModels": {"implement": "gpt-code", "spec": "gpt-cheap"},
        }
    )
    # Resolution: complex ignores the economy overrides, standard keeps them.
    assert settings.effective_model("implement", "complex") == "gpt-shared"
    assert settings.effective_model("spec", "complex") == "gpt-shared"
    assert settings.effective_model("implement") == "gpt-code"
    assert settings.effective_model("implement", "standard") == "gpt-code"

    real = RecordingGateway("real-answer")
    router = SettingsRoutingGateway(
        settings,
        RecordingGateway("scripted"),
        gateway_factory=lambda s, t: real,
    )

    def call(metadata: dict) -> str | None:
        return router.complete(
            ModelRequest(
                messages=[ModelMessage(role="user", content="hi")],
                metadata=metadata,
            )
        ).model

    assert call({"agentId": "agent-implement", "modelTier": "complex"}) == "gpt-shared"
    assert call({"agentId": "agent-implement"}) == "gpt-code"
    assert call({"agentId": "agent-spec", "modelTier": "complex"}) == "gpt-shared"


class _RecordingTransport:
    def __init__(self) -> None:
        self.models: list[str] = []

    def post(self, url, *, headers, body, timeout_seconds):  # noqa: ANN001, ANN202
        self.models.append(json.loads(body)["model"])
        payload = {
            "model": "whatever",
            "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        }
        return 200, {}, json.dumps(payload).encode()


def test_connection_test_uses_the_agents_effective_model(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    settings.update(
        {
            "provider": "openai",
            "model": "gpt-shared",
            "apiKey": "sk-1",
            "agentModels": {"fix": "gpt-fix"},
        }
    )
    transport = _RecordingTransport()
    assert settings.test(transport)["ok"] is True
    assert settings.test(transport, agent="fix")["ok"] is True
    assert settings.test(transport, agent="spec")["ok"] is True
    assert transport.models == ["gpt-shared", "gpt-fix", "gpt-shared"]
    unknown = settings.test(transport, agent="test")
    assert unknown["ok"] is False
    assert "Unknown agent" in unknown["message"]


# ---------------------------------------------------------------------------
# model id normalisation on save and load (FIX-1 Stage 1)
# ---------------------------------------------------------------------------


def test_update_normalises_model_ids_and_returns_them(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    updated = settings.update(
        {
            "provider": "custom",
            "baseUrl": "http://127.0.0.1:4141/v1",
            "apiKey": "key-1",
            "model": "\ufeffclaude-sonnet-5.5 ",
            "agentModels": {"plan": "claude\u2011haiku\u20114.5"},
        }
    )
    assert updated["model"] == "claude-sonnet-5.5"
    assert updated["agentModels"] == {"plan": "claude-haiku-4.5"}
    assert settings.current()["model"] == "claude-sonnet-5.5"
    assert settings.agent_models() == {"plan": "claude-haiku-4.5"}


def test_update_rejects_invalid_and_doubled_ids(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    with pytest.raises(ValueError) as caught:
        settings.update({"provider": "custom", "baseUrl": "http://x/v1", "model": "bad@id"})
    assert "U+0040" in str(caught.value)
    with pytest.raises(ValueError) as caught:
        settings.update(
            {
                "provider": "custom",
                "baseUrl": "http://x/v1",
                "model": "gpt-shared",
                "agentModels": {"review": "gpt-4.1gpt-4.1"},
            }
        )
    assert "'gpt-4.1' alone" in str(caught.value)
    # A rejected save leaves the previous settings untouched.
    assert settings.current()["provider"] == "scripted"


def test_load_normalises_stored_ids_and_warns(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
    path = tmp_path / "model-settings.json"
    path.write_text(
        json.dumps(
            {
                "provider": "custom",
                "model": "claude\u2011sonnet\u20115.5",
                "baseUrl": "http://127.0.0.1:4141/v1",
                "apiKey": "key-1",
                "agentModels": {"plan": "claude\u2011haiku\u20114.5"},
            }
        ),
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING, logger="asf.api.model_ids"):
        settings = ModelSettings(path)
    assert settings.current()["model"] == "claude-sonnet-5.5"
    assert settings.agent_models() == {"plan": "claude-haiku-4.5"}
    assert caplog.text.count("normalised on load") == 2


def test_load_keeps_an_invalid_id_and_still_starts(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
    path = tmp_path / "model-settings.json"
    path.write_text(
        json.dumps({"provider": "custom", "model": "bad@id"}),
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING, logger="asf.api.model_ids"):
        settings = ModelSettings(path)
    assert settings.current()["model"] == "bad@id"
    assert "invalid" in caplog.text


def test_endpoint_label_is_host_and_port_only(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    settings.update(
        {
            "provider": "custom",
            "model": "muse-x",
            "baseUrl": "http://user:SECRET@127.0.0.1:18610/v1?token=abc",
            "apiKey": "key-1",
        }
    )
    router = SettingsRoutingGateway(settings, RecordingGateway("scripted"))
    label = router.endpoint_label("agent-spec")
    assert label == "127.0.0.1:18610"
    assert "SECRET" not in label
    assert "token" not in label


def test_endpoint_label_distinguishes_ports_and_agents(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    settings.update(
        {
            "provider": "custom",
            "model": "muse-x",
            "baseUrl": "http://127.0.0.1:18610/v1",
            "apiKey": "key-1",
            "agentConnections": {
                "review": {"baseUrl": "http://127.0.0.1:18620/v1"},
            },
        }
    )
    router = SettingsRoutingGateway(settings, RecordingGateway("scripted"))
    assert router.endpoint_label("agent-spec") == "127.0.0.1:18610"
    assert router.endpoint_label("agent-review") == "127.0.0.1:18620"


def test_endpoint_label_is_none_for_scripted(tmp_path: Path):
    settings = ModelSettings(tmp_path / "s.json")
    router = SettingsRoutingGateway(settings, RecordingGateway("scripted"))
    assert router.endpoint_label("agent-spec") is None
