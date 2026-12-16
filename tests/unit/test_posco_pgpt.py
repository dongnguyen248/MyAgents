from __future__ import annotations

import base64
import json
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.configured_gateway import build_configured_gateway
from asf.api.model_catalogue import ModelCatalogueError, list_models
from asf.contracts.models import ModelMessage, ModelRequest
from asf.integrations.posco_auth import (
    PoscoAuthClient,
    PoscoAuthError,
    PoscoCredentials,
    PoscoHttpRequest,
    PoscoHttpResponse,
    PoscoSessionManager,
    resolve_posco_credentials,
)
from asf.integrations.posco_pgpt import PoscoPgptConfig, PoscoPgptGateway
from asf.models.errors import ModelGatewayError


def _make_fake_jwt(exp_offset: int = 3600, loginid: str = "testuser", compcd: str = "363") -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    payload_obj = {"loginid": loginid, "compcd": compcd, "exp": int(time.time()) + exp_offset}
    payload = base64.urlsafe_b64encode(json.dumps(payload_obj).encode()).decode().rstrip("=")
    return f"{header}.{payload}.testsignature"


class _FakePoscoHttp:
    def __init__(self, jwt_token: str, *, fail_login: bool = False) -> None:
        self.jwt_token = jwt_token
        self.fail_login = fail_login
        self.calls: list[tuple[str, str]] = []
        self.cookies: dict[str, str] = {}

    def set_cookie(self, name: str, value: str, domain: str) -> None:
        self.cookies[f"{domain}:{name}"] = value

    def send(self, req: PoscoHttpRequest) -> PoscoHttpResponse:
        self.calls.append((req.method, req.url))
        if "login_proc.jsp" in req.url:
            if self.fail_login:
                return PoscoHttpResponse(
                    status=200,
                    url=req.url,
                    headers={},
                    body=b"<form action='login_proc.jsp'>Please input</form>",
                )
            return PoscoHttpResponse(
                status=200,
                url="https://one.posco.net/ep/main",
                headers={},
                body=(
                    b"<html><script>var windowOpenAppsArray=[];"
                    b"appUrlArray.push('https://one.posco.net/sso?redir_url=http://aigpt.posco.net/gpgpta01-gpt/service/loginV2');"
                    b"</script></html>"
                ),
            )
        if "sso?redir_url" in req.url:
            return PoscoHttpResponse(
                status=200,
                url=f"http://aigpt.posco.net/gpgpta01-gpt/main_V2.html?q={self.jwt_token}",
                headers={},
                body=b"<html>ok</html>",
            )
        return PoscoHttpResponse(status=200, url=req.url, headers={}, body=b"<html></html>")


class _RecordingPgptTransport:
    def __init__(self, responses: list[tuple[int, dict[str, str], bytes]]) -> None:
        self.responses = list(responses)
        self.requests: list[tuple[str, dict[str, str], bytes]] = []

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
    ) -> tuple[int, Mapping[str, str], bytes]:
        self.requests.append((url, headers, body))
        return self.responses.pop(0)


def test_resolve_credentials_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    jwt = _make_fake_jwt()
    creds_jwt = resolve_posco_credentials(jwt)
    assert creds_jwt.jwt_token == jwt

    creds_pair = resolve_posco_credentials("alice:secret-pass")
    assert creds_pair.username == "alice"
    assert creds_pair.password == "secret-pass"

    monkeypatch.setenv("POSCO_USERNAME", "envuser")
    monkeypatch.setenv("POSCO_PASSWORD", "envpass")
    creds_env = resolve_posco_credentials("env")
    assert creds_env.username == "envuser"
    assert creds_env.password == "envpass"

    monkeypatch.delenv("POSCO_USERNAME", raising=False)
    monkeypatch.delenv("POSCO_PASSWORD", raising=False)
    with pytest.raises(PoscoAuthError, match="POSCO credentials missing"):
        resolve_posco_credentials("")


def test_posco_auth_and_session_cache(tmp_path: Path) -> None:
    jwt = _make_fake_jwt()
    http = _FakePoscoHttp(jwt)
    manager = PoscoSessionManager(cache_dir=tmp_path, http_client=http)
    creds = PoscoCredentials(username="alice", password="pw")

    token1, payload1 = manager.get_jwt_session(creds)
    assert token1 == jwt
    assert payload1["loginid"] == "testuser"
    first_call_count = len(http.calls)

    token2, _ = manager.get_jwt_session(creds)
    assert token2 == jwt
    assert len(http.calls) == first_call_count

    token3, _ = manager.get_jwt_session(creds, force_refresh=True)
    assert token3 == jwt
    assert len(http.calls) > first_call_count


def test_posco_auth_rejects_bad_login() -> None:
    http = _FakePoscoHttp(_make_fake_jwt(), fail_login=True)
    client = PoscoAuthClient(http_client=http)
    with pytest.raises(PoscoAuthError, match="POSCO login failed"):
        client.login("alice", "wrong")


def test_pgpt_gateway_parses_sse_and_sends_multipart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("POSCO_PGPT_ROOM_ID", raising=False)
    jwt = _make_fake_jwt()
    sse_body = (
        b'event: message\ndata: {"content": "Hello "}\n\n'
        b'event: message\ndata: {"content": "POSCO"}\n\n'
        b'event: done\ndata: {"contextGauge": {"used": 42}}\n\n'
    )
    transport = _RecordingPgptTransport([(200, {"content-type": "text/event-stream"}, sse_body)])
    gateway = PoscoPgptGateway(
        PoscoPgptConfig(
            api_key=jwt,
            model="gpt-5.2",
            transport=transport,
            session_manager=PoscoSessionManager(cache_dir=tmp_path),
        )
    )
    resp = gateway.complete(
        ModelRequest(
            messages=[
                ModelMessage(role="system", content="Be concise."),
                ModelMessage(role="user", content="Say hi"),
            ],
            metadata={"agentId": "agent-spec", "requestId": "req-123"},
        )
    )
    assert resp.content == "Hello POSCO"
    assert resp.usage.prompt_tokens == 42
    assert len(transport.requests) == 1
    url, headers, body = transport.requests[0]
    assert url.endswith("/chat/send")
    assert headers["Authorization"] == f"Bearer {jwt}"
    assert b'name="contentlist"' in body
    assert b"[SYSTEM]" in body and b"[USER]" in body


def test_pgpt_gateway_falls_back_to_default_room_on_derived_room_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("POSCO_PGPT_ROOM_ID", raising=False)
    jwt = _make_fake_jwt()
    transport = _RecordingPgptTransport(
        [
            (400, {}, b'{"error": "invalid room"}'),
            (200, {"content-type": "application/json"}, b'{"content": "Recovered"}'),
        ]
    )
    gateway = PoscoPgptGateway(
        PoscoPgptConfig(
            api_key=jwt,
            transport=transport,
            session_manager=PoscoSessionManager(cache_dir=tmp_path),
        )
    )
    resp = gateway.complete(
        ModelRequest(
            messages=[ModelMessage(role="user", content="Hi")],
            metadata={"agentId": "agent-plan", "requestId": "req-xyz"},
        )
    )
    assert resp.content == "Recovered"
    assert len(transport.requests) == 2
    assert b'"roomId": "5020105"' in transport.requests[1][2]


def test_pgpt_gateway_refreshes_expired_session_on_401(tmp_path: Path) -> None:
    old_jwt = _make_fake_jwt(loginid="u1")
    new_jwt = _make_fake_jwt(loginid="u2")
    http = _FakePoscoHttp(new_jwt)
    manager = PoscoSessionManager(cache_dir=tmp_path, http_client=http)
    manager._save_cached("alice", old_jwt, {"loginid": "u1", "exp": int(time.time()) + 3600})
    transport = _RecordingPgptTransport(
        [
            (401, {}, b"unauthorized"),
            (200, {"content-type": "application/json"}, b'{"answer": "Refreshed"}'),
        ]
    )
    gateway = PoscoPgptGateway(
        PoscoPgptConfig(
            api_key="alice:pw",
            transport=transport,
            session_manager=manager,
        )
    )
    resp = gateway.complete(ModelRequest(messages=[ModelMessage(role="user", content="Hi")]))
    assert resp.content == "Refreshed"
    assert transport.requests[0][1]["Authorization"] == f"Bearer {old_jwt}"
    assert transport.requests[1][1]["Authorization"] == f"Bearer {new_jwt}"


def test_pgpt_gateway_stream_error_raises_invalid_response(tmp_path: Path) -> None:
    jwt = _make_fake_jwt()
    transport = _RecordingPgptTransport(
        [(200, {"content-type": "text/event-stream"}, b'event: error\ndata: "boom"\n\n')]
    )
    gateway = PoscoPgptGateway(
        PoscoPgptConfig(
            api_key=jwt,
            transport=transport,
            session_manager=PoscoSessionManager(cache_dir=tmp_path),
        )
    )
    with pytest.raises(ModelGatewayError, match="P-GPT stream error"):
        gateway.complete(ModelRequest(messages=[ModelMessage(role="user", content="Hi")]))


def test_configured_gateway_and_model_catalogue_posco_pgpt() -> None:
    jwt = _make_fake_jwt()
    gw = build_configured_gateway(
        {
            "provider": "posco-pgpt",
            "model": "gpt-5.2",
            "apiKey": jwt,
            "baseUrl": "",
        }
    )
    assert isinstance(gw, PoscoPgptGateway)

    def fake_fetch(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        assert url.endswith("/api/llm/models?functionId=chat")
        assert headers["Authorization"] == f"Bearer {jwt}"
        return 200, json.dumps({"data": [{"modelName": "gpt-5.2"}, {"modelId": "gpt-4o"}]}).encode()

    models = list_models("posco-pgpt", api_key=jwt, fetch=fake_fetch)
    assert models == ["gpt-5.2", "gpt-4o"]

    with pytest.raises(ModelCatalogueError, match="reported no models"):
        list_models("posco-pgpt", api_key=jwt, fetch=lambda _u, _h, _t: (200, b"[]"))


def test_llm_profiles_allows_spaces_only_for_posco_pgpt(tmp_path: Path) -> None:
    from asf.api.llm_profiles import LlmProfiles

    store = LlmProfiles(tmp_path / "llm-profiles.json")
    saved = store.save(
        "posco-spec",
        {
            "name": "SPEC",
            "provider": "posco-pgpt",
            "model": "Claude Sonnet 4.6",
            "models": ["Claude Sonnet 4.5", "Claude Sonnet 4.6", "GPT-5.2-Thinking"],
            "apiKey": "env",
        },
    )
    assert saved["model"] == "Claude Sonnet 4.6"
    assert "Claude Sonnet 4.5" in saved["models"]

    with pytest.raises(ValueError, match="U\\+0020"):
        store.save(
            "openai-bad",
            {
                "name": "OpenAI",
                "provider": "openai",
                "model": "Claude Sonnet 4.6",
                "apiKey": "sk-test",
            },
        )


def test_effective_settings_drops_shared_base_url_when_provider_changes() -> None:
    from asf.api.agent_connections import effective_settings

    shared = {"provider": "meta", "baseUrl": "http://127.0.0.1:18610/v1", "apiKey": "k1"}
    profile = {
        "provider": "posco-pgpt",
        "baseUrl": "",
        "apiKey": "alice:pw",
        "headers": {},
        "timeoutSeconds": None,
    }
    eff = effective_settings(shared, profile)  # type: ignore[arg-type]
    assert eff["provider"] == "posco-pgpt"
    assert eff["baseUrl"] == ""


def test_model_settings_allows_spaces_when_switching_agent_to_posco_pgpt(tmp_path: Path) -> None:
    from asf.api.model_settings import ModelSettings

    settings = ModelSettings(tmp_path / "model-settings.json")
    settings.update(
        {
            "provider": "meta",
            "baseUrl": "http://127.0.0.1:18610/v1",
            "model": "muse-chat",
            "apiKey": "k1",
            "agentConnections": {
                "implement": {
                    "provider": "custom",
                    "baseUrl": "http://127.0.0.1:18620/v1",
                    "apiKey": "k2",
                }
            },
            "agentModels": {"implement": "muse-chat"},
        }
    )
    updated = settings.update(
        {
            "agentConnections": {
                "implement": {"provider": "posco-pgpt", "baseUrl": "", "apiKey": "alice:pw"}
            },
            "agentModels": {"implement": "Claude Sonnet 4.6"},
        }
    )
    assert updated["agentModels"]["implement"] == "Claude Sonnet 4.6"
