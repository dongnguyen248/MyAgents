"""Asking a model endpoint which model ids it offers.

The dashboard's LLM page lists what an endpoint reports so the operator
picks a model instead of typing an id from memory. Providers differ in
where that list lives and how it is shaped:

- OpenAI-compatible endpoints (OpenAI, GitHub Models, Meta, and local
  proxies such as muse2api) answer ``GET {base}/models`` with
  ``{"data": [{"id": "..."}]}``. A proxy whose base URL is the bare host
  answers on ``/v1/models`` instead, so both are tried.
- Gemini answers ``GET {base}/models`` with ``{"models": [{"name":
  "models/gemini-2.0-flash", ...}]}`` and takes the key in the query
  string rather than a bearer header.
- Other gateways answer with a bare list, or with the ids as the keys of
  an object (the registered-models shape). All of those are read.

Nothing here invents ids: an endpoint that errors, answers with an
unsupported body or reports nothing is an explicit failure the page
shows, because a wrong id would only fail later, mid-run.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import quote, urlsplit

from asf.api.configured_gateway import DEFAULT_BASE_URLS
from asf.common.constants.llm import DEFAULT_GEMINI_BASE_URL
from asf.integrations.posco_auth import PoscoAuthError
from asf.integrations.posco_pgpt import list_pgpt_models

__all__ = [
    "LIST_TIMEOUT_SECONDS",
    "MAX_MODELS",
    "ModelCatalogueError",
    "list_models",
    "models_urls",
]

#: The page renders the list in a select; past this it is unusable anyway.
MAX_MODELS = 300

LIST_TIMEOUT_SECONDS = 20.0

_SNIPPET_CHARS = 240

_GEMINI_DEFAULT = DEFAULT_GEMINI_BASE_URL

#: ``GET`` seam: (url, headers, timeout) -> (status, body). Tests inject one.
Fetch = Callable[[str, Mapping[str, str], float], tuple[int, bytes]]


class ModelCatalogueError(Exception):
    """The endpoint could not say which models it offers."""


def _clean_base(provider: str, base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")].rstrip("/")
    if not base:
        base = DEFAULT_BASE_URLS.get(provider, "")
    if not base and provider == "gemini":
        base = _GEMINI_DEFAULT
    if not base.startswith(("http://", "https://")):
        raise ModelCatalogueError(
            f"No usable endpoint for provider {provider!r}: "
            "set the profile's base URL (http or https).",
        )
    return base


def models_urls(provider: str, base_url: str = "") -> list[str]:
    """The URLs to try, in order, for this provider's model list."""
    base = _clean_base(provider, base_url)
    if base.endswith("/models"):
        return [base]
    urls = [f"{base}/models"]
    if provider != "gemini" and not base.endswith("/v1"):
        # The bare-host proxy case: muse2api and friends serve /v1/models.
        urls.append(f"{base}/v1/models")
    return urls


def _headers(provider: str, api_key: str) -> list[dict[str, str]]:
    """Header variants to try; the second one only after a 401/403."""
    key = api_key.strip()
    if provider == "gemini":
        # Gemini takes the key as a query parameter (see _with_key).
        return [{"Accept": "application/json"}]
    if not key:
        return [{"Accept": "application/json"}]
    bearer = {"Accept": "application/json", "Authorization": f"Bearer {key}"}
    if provider == "github-models":
        return [bearer]
    return [bearer, {"Accept": "application/json", "x-api-key": key}]


def _with_key(url: str, provider: str, api_key: str) -> str:
    key = api_key.strip()
    if provider != "gemini" or not key:
        return url
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}key={quote(key)}"


def _host(url: str) -> str:
    return urlsplit(url).netloc or url


def _json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _snippet(body: bytes) -> str:
    text = " ".join(body.decode("utf-8", "replace").split())
    return f": {text[:_SNIPPET_CHARS]}" if text else ""


def _item_id(item: Any) -> str | None:
    if isinstance(item, str):
        return item.strip() or None
    if not isinstance(item, Mapping):
        return None
    methods = item.get("supportedGenerationMethods")
    non_chat = (
        isinstance(methods, Sequence)
        and not isinstance(methods, str)
        and "generateContent" not in methods
    )
    if non_chat:
        return None  # embeddings and other non-chat entries
    for field in ("id", "name", "model"):
        value = item.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip().removeprefix("models/")
    return None


def _payload_items(payload: Any) -> list[Any]:
    """The model entries of a provider's list response, whatever its shape."""
    if isinstance(payload, Mapping):
        for field in ("data", "models", "items"):
            if field in payload:
                return _payload_items(payload[field])
        if payload and all(isinstance(value, Mapping) for value in payload.values()):
            return [{"id": str(key)} for key in payload]
        return []
    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes)):
        return list(payload)
    return []


def model_ids(payload: Any) -> list[str]:
    """The ids in a list response, deduplicated, in the order reported."""
    ids: list[str] = []
    for item in _payload_items(payload):
        model = _item_id(item)
        if model is not None and model not in ids:
            ids.append(model)
    return ids[:MAX_MODELS]


def _get(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ModelCatalogueError(f"Could not reach {_host(url)}: {error}") from None


def _attempt(
    fetch: Fetch,
    url: str,
    headers: Mapping[str, str],
    timeout: float,
) -> tuple[list[str] | None, int, str]:
    status, body = fetch(url, headers, timeout)
    if status != 200:
        return None, status, f"{_host(url)} answered {status}{_snippet(body)}"
    payload = _json(body)
    if payload is None:
        return None, status, f"{_host(url)} answered with something that is not JSON"
    models = model_ids(payload)
    if not models:
        return None, status, f"{_host(url)} reported no models"
    return models, status, ""


def list_models(
    provider: str,
    base_url: str = "",
    api_key: str = "",
    *,
    fetch: Fetch | None = None,
) -> list[str]:
    """The model ids `provider` reports at `base_url`; raises on failure.

    Each candidate URL is tried with the bearer header first; a 401/403
    is retried once with ``x-api-key``, which is what several
    OpenAI-compatible proxies want instead.
    """
    if provider == "posco-pgpt":
        try:
            pgpt_models = list_pgpt_models(base_url=base_url, api_key=api_key, fetch=fetch)
        except PoscoAuthError as exc:
            raise ModelCatalogueError(str(exc)) from None
        if not pgpt_models:
            raise ModelCatalogueError("POSCO P-GPT reported no models")
        return pgpt_models
    get = fetch or _get
    problem = ""
    for url in models_urls(provider, base_url):
        target = _with_key(url, provider, api_key)
        for headers in _headers(provider, api_key):
            models, status, problem = _attempt(get, target, headers, LIST_TIMEOUT_SECONDS)
            if models is not None:
                return models
            if status not in (401, 403):
                break
    raise ModelCatalogueError(problem or "The endpoint returned no models")
