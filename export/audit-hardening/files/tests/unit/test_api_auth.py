"""The operator-token guard in front of every route of the dashboard API."""

from __future__ import annotations

import os

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from pathlib import Path

from fastapi.testclient import TestClient

from asf.api.app import create_app
from asf.api.auth import (
    OPERATOR_ENV_VAR,
    OPERATOR_FILE_NAME,
    GuardPolicy,
    prepare_operator_token,
    read_or_create_token_file,
    resolve_operator_token,
    token_matches,
)
from asf.api.server_config import server_run_options
from tests.unit.test_api_service import build_service

VALID_AUTH = "op-value-unit"
WRONG_AUTH = "op-value-wrong"
DASHBOARD_ORIGIN = "http://localhost:5173"
BEARER = {"Authorization": f"Bearer {VALID_AUTH}"}
CUSTOM_HEADER = {"X-Operator-Token": VALID_AUTH}
PRIVATE_FILE_MODE = 0o600
GROUP_OTHER_BITS = 0o077


@pytest.fixture(autouse=True)
def no_ambient_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(OPERATOR_ENV_VAR, raising=False)


def guarded_client() -> TestClient:
    service, _metrics = build_service()
    return TestClient(create_app(service, guard=GuardPolicy(token=VALID_AUTH)))


def test_health_is_exempt_and_a_route_is_not() -> None:
    client = guarded_client()
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/agents").status_code == 401
    assert client.get("/docs").status_code == 401
    assert client.get("/openapi.json").status_code == 401


def test_missing_token_reports_its_own_detail() -> None:
    response = guarded_client().get("/agents")
    assert response.status_code == 401
    assert response.json()["detail"] == "Missing operator token"


@pytest.mark.parametrize("headers", [BEARER, CUSTOM_HEADER])
def test_both_header_shapes_are_accepted(headers: dict[str, str]) -> None:
    assert guarded_client().get("/agents", headers=headers).status_code == 200


def test_wrong_token_is_403() -> None:
    response = guarded_client().get("/agents", headers={"Authorization": f"Bearer {WRONG_AUTH}"})
    assert response.status_code == 403
    assert response.json()["detail"] == "Invalid operator token"


def test_unsafe_method_with_foreign_origin_is_403() -> None:
    headers = {**BEARER, "Origin": "https://evil.example"}
    response = guarded_client().post("/runs/run-1/cancel", headers=headers)
    assert response.status_code == 403
    assert response.json()["detail"] == "Origin not allowed"
    assert "access-control-allow-origin" not in response.headers


def test_cross_site_fetch_metadata_is_403() -> None:
    headers = {**BEARER, "Sec-Fetch-Site": "cross-site"}
    response = guarded_client().post("/runs/run-1/cancel", headers=headers)
    assert response.status_code == 403
    assert response.json()["detail"] == "Cross-site request rejected"


def test_non_loopback_host_is_400() -> None:
    response = guarded_client().get("/agents", headers={**BEARER, "Host": "evil.example"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid host header"


@pytest.mark.parametrize("host", ["127.0.0.1:8000", "[::1]:8000", "localhost:5173"])
def test_loopback_hosts_with_a_port_are_accepted(host: str) -> None:
    assert guarded_client().get("/agents", headers={**BEARER, "Host": host}).status_code == 200


def test_preflight_never_needs_a_token() -> None:
    headers = {
        "Origin": DASHBOARD_ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization",
    }
    response = guarded_client().options("/runs/run-1/cancel", headers=headers)
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == DASHBOARD_ORIGIN


@pytest.mark.parametrize(
    ("method", "path", "headers", "status"),
    [
        ("get", "/agents", {}, 401),
        ("get", "/agents", {"Host": "evil.example"}, 400),
    ],
)
def test_rejections_still_carry_cors_headers(
    method: str, path: str, headers: dict[str, str], status: int
) -> None:
    merged = {"Origin": DASHBOARD_ORIGIN, **headers}
    response = getattr(guarded_client(), method)(path, headers=merged)
    assert response.status_code == status
    assert response.headers["access-control-allow-origin"] == DASHBOARD_ORIGIN


def test_a_bad_token_on_a_post_still_carries_cors_headers() -> None:
    headers = {"Origin": DASHBOARD_ORIGIN, "Authorization": f"Bearer {WRONG_AUTH}"}
    response = guarded_client().post("/runs/run-1/cancel", headers=headers)
    assert response.status_code == 403
    assert response.headers["access-control-allow-origin"] == DASHBOARD_ORIGIN


def test_streams_accept_the_query_token_on_their_two_paths() -> None:
    client = guarded_client()
    assert client.get("/events").status_code == 401
    assert client.get(f"/events?token={WRONG_AUTH}").status_code == 403
    assert client.get("/map/events").status_code == 401
    with client.stream("GET", f"/events?token={VALID_AUTH}") as response:
        assert response.status_code == 200


def test_query_token_is_rejected_on_every_other_path() -> None:
    response = guarded_client().get(f"/agents?token={VALID_AUTH}")
    assert response.status_code == 401


def test_map_routes_sit_behind_the_guard() -> None:
    client = guarded_client()
    assert client.get("/map/snapshot").status_code == 401
    assert client.get("/map/snapshot", headers=BEARER).status_code != 401


def test_without_a_configured_token_the_app_is_open() -> None:
    service, _metrics = build_service()
    assert TestClient(create_app(service)).get("/agents").status_code == 200


def test_an_environment_token_guards_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(OPERATOR_ENV_VAR, VALID_AUTH)
    service, _metrics = build_service()
    client = TestClient(create_app(service))
    assert client.get("/agents").status_code == 401
    assert client.get("/agents", headers=BEARER).status_code == 200


def test_token_matches_is_exact() -> None:
    assert token_matches(VALID_AUTH, VALID_AUTH)
    assert not token_matches(VALID_AUTH, WRONG_AUTH)
    assert not token_matches("", VALID_AUTH)
    assert not token_matches(VALID_AUTH, "")


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes only")
def test_token_file_is_created_private(tmp_path: Path) -> None:
    path = tmp_path / OPERATOR_FILE_NAME
    token = read_or_create_token_file(path)
    assert len(token) >= 32
    assert path.read_text(encoding="utf-8").strip() == token
    assert path.stat().st_mode & GROUP_OTHER_BITS == 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes only")
def test_a_loose_token_file_is_tightened_and_kept(tmp_path: Path) -> None:
    path = tmp_path / OPERATOR_FILE_NAME
    path.write_text("op-existing-value\n", encoding="utf-8")
    path.chmod(0o644)
    assert read_or_create_token_file(path) == "op-existing-value"
    assert path.stat().st_mode & GROUP_OTHER_BITS == 0


def test_an_empty_token_file_is_regenerated(tmp_path: Path) -> None:
    path = tmp_path / OPERATOR_FILE_NAME
    path.write_text("\n", encoding="utf-8")
    assert read_or_create_token_file(path) != ""


def test_resolve_prefers_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(OPERATOR_ENV_VAR, VALID_AUTH)
    path = tmp_path / OPERATOR_FILE_NAME
    assert resolve_operator_token(path) == VALID_AUTH
    assert not path.exists()


def test_prepare_operator_token_names_its_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(OPERATOR_ENV_VAR, VALID_AUTH)
    assert prepare_operator_token(tmp_path) == (VALID_AUTH, OPERATOR_ENV_VAR)
    monkeypatch.delenv(OPERATOR_ENV_VAR)
    token, origin = prepare_operator_token(tmp_path)
    assert token != VALID_AUTH
    assert origin == str(tmp_path / OPERATOR_FILE_NAME)


def test_the_served_app_keeps_the_token_out_of_the_access_log() -> None:
    options = server_run_options(8000)
    assert options["access_log"] is False
    assert options["host"] == "127.0.0.1"
    assert options["port"] == 8000
