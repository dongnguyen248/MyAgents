"""Reading a model list from the many shapes providers answer with."""

import json

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.model_catalogue import (
    ModelCatalogueError,
    list_models,
    model_ids,
    models_urls,
)


def _fetch(status: int, payload: object) -> tuple[int, bytes]:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return status, body


def test_openai_shape_is_read() -> None:
    payload = {"object": "list", "data": [{"id": "gpt-4o"}, {"id": "o3-mini"}]}
    assert model_ids(payload) == ["gpt-4o", "o3-mini"]


def test_a_bare_list_is_read() -> None:
    assert model_ids(["muse-chat", "qwen-coder"]) == ["muse-chat", "qwen-coder"]


def test_a_registry_keyed_by_id_is_read() -> None:
    payload = {"models": {"muse-chat": {"context": 8192}, "muse-spark": {}}}
    assert model_ids(payload) == ["muse-chat", "muse-spark"]


def test_gemini_names_lose_their_prefix_and_non_chat_models_drop_out() -> None:
    payload = {
        "models": [
            {"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
        ]
    }
    assert model_ids(payload) == ["gemini-2.0-flash"]


def test_ids_are_deduplicated_in_order() -> None:
    payload = {"data": [{"id": "a"}, {"id": "b"}, {"id": "a"}]}
    assert model_ids(payload) == ["a", "b"]


def _always(status: int, payload: object):
    def fetch(url: str, headers: object, timeout: float) -> tuple[int, bytes]:
        return _fetch(status, payload)

    return fetch


def test_an_error_body_reports_a_failure() -> None:
    fetch = _always(401, {"error": "invalid key"})
    with pytest.raises(ModelCatalogueError, match="answered 401"):
        list_models("custom", "http://127.0.0.1:18610/v1", "sk-x", fetch=fetch)


def test_a_bare_host_proxy_falls_back_to_v1_models() -> None:
    seen: list[str] = []

    def fetch(url: str, headers: object, timeout: float) -> tuple[int, bytes]:
        seen.append(url)
        if url.endswith("/v1/models"):
            return _fetch(200, {"data": [{"id": "muse-chat"}]})
        return _fetch(404, b"not found")

    models = list_models("custom", "http://127.0.0.1:18610", "sk-x", fetch=fetch)
    assert models == ["muse-chat"]
    assert seen == ["http://127.0.0.1:18610/models", "http://127.0.0.1:18610/v1/models"]


def test_a_401_falls_back_to_the_x_api_key_header() -> None:
    seen: list[dict[str, str]] = []

    def fetch(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        seen.append(dict(headers))
        if "x-api-key" in headers:
            return _fetch(200, {"data": [{"id": "muse-chat"}]})
        return _fetch(401, b"unauthorized")

    assert list_models("custom", "http://proxy/v1", "sk-x", fetch=fetch) == ["muse-chat"]
    assert seen[0]["Authorization"] == "Bearer sk-x"
    assert seen[1]["x-api-key"] == "sk-x"


def test_gemini_puts_the_key_in_the_query_string() -> None:
    urls: list[str] = []

    def fetch(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        urls.append(url)
        assert "Authorization" not in headers
        return _fetch(200, {"models": [{"name": "models/gemini-2.0-flash"}]})

    assert list_models("gemini", "", "AIza-test", fetch=fetch) == ["gemini-2.0-flash"]
    assert urls == [
        "https://generativelanguage.googleapis.com/v1beta/models?key=AIza-test",
    ]


def test_a_chat_completions_base_url_is_trimmed() -> None:
    assert models_urls("custom", "http://proxy/v1/chat/completions") == ["http://proxy/v1/models"]


def test_a_base_url_without_a_scheme_is_refused() -> None:
    with pytest.raises(ModelCatalogueError, match="base URL"):
        models_urls("custom", "127.0.0.1:18610")


def test_a_non_json_answer_is_reported() -> None:
    fetch = _always(200, b"<html>gateway</html>")
    with pytest.raises(ModelCatalogueError, match="not JSON"):
        list_models("custom", "http://proxy/v1", "", fetch=fetch)


def test_an_empty_list_is_a_failure_not_an_empty_success() -> None:
    fetch = _always(200, {"data": []})
    with pytest.raises(ModelCatalogueError, match="no models"):
        list_models("custom", "http://proxy/v1", "", fetch=fetch)
