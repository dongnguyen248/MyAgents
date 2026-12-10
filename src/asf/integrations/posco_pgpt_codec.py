"""Payload encoding, SSE/JSON response parsing, and model list helpers for POSCO P-GPT."""

from __future__ import annotations

import http.client
import json
import uuid
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from asf.agents._shared.security import redact_text
from asf.common.constants.llm import DEFAULT_POSCO_PGPT_BASE_URL
from asf.contracts.models import ModelUsage
from asf.integrations.posco_auth import (
    PoscoAuthError,
    PoscoSessionManager,
    resolve_posco_credentials,
)
from asf.models.errors import ModelGatewayError

__all__ = [
    "FetchFn",
    "encode_multipart_contentlist",
    "list_pgpt_models",
    "origin_for",
    "parse_pgpt_response",
]

_AUTH_HTTP_STATUSES = {401, 403}
_PROVIDER_SNIPPET_MAX = 240
_MODEL_ID_KEYS = ("modelName", "modelId", "id", "name", "code", "value")
_LIST_CONTAINER_KEYS = ("data", "models", "list", "result", "items", "content")

FetchFn = Callable[[str, Mapping[str, str], float], tuple[int, bytes]]


def origin_for(base_url: str) -> str:
    parsed = urlsplit(base_url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return "http://aigpt.posco.net"


def encode_multipart_contentlist(payload: list[dict[str, Any]]) -> tuple[bytes, str]:
    boundary = f"----AsfPgptBoundary{uuid.uuid4().hex}"
    body_json = json.dumps(payload, ensure_ascii=False)
    lines = [
        f"--{boundary}",
        'Content-Disposition: form-data; name="contentlist"; filename="blob"',
        "Content-Type: application/json",
        "",
        body_json,
        f"--{boundary}--",
        "",
    ]
    return "\r\n".join(lines).encode("utf-8"), f"multipart/form-data; boundary={boundary}"


def _parse_json_or_raw(raw_data: str) -> Any:
    try:
        return json.loads(raw_data)
    except ValueError:
        return raw_data


def _extract_gauge_usage(parsed: Mapping[str, Any], fallback: ModelUsage) -> ModelUsage:
    gauge = parsed.get("contextGauge")
    if not isinstance(gauge, dict):
        return fallback
    used = gauge.get("used")
    if isinstance(used, int) and used >= 0:
        return ModelUsage(prompt_tokens=used, completion_tokens=0)
    return fallback


def _parse_sse_event(ev: str, lines: list[str], chunks: list[str], usage: ModelUsage) -> ModelUsage:
    parsed = _parse_json_or_raw("\n".join(lines))
    if ev == "error":
        snippet = redact_text(str(parsed))[:_PROVIDER_SNIPPET_MAX]
        raise ModelGatewayError("LLM_INVALID_RESPONSE", f"P-GPT stream error: {snippet}")
    if ev == "message" and isinstance(parsed, dict):
        chunk = parsed.get("content", "")
        if isinstance(chunk, str) and chunk:
            chunks.append(chunk)
    elif ev == "done" and isinstance(parsed, dict):
        return _extract_gauge_usage(parsed, usage)
    return usage


def _parse_sse_body(text: str) -> tuple[str, ModelUsage] | None:
    chunks: list[str] = []
    event_name = "message"
    data_lines: list[str] = []
    usage = ModelUsage(prompt_tokens=0, completion_tokens=0)
    saw_sse = False
    for raw_line in text.splitlines():
        if raw_line.startswith("event:"):
            event_name = raw_line[6:].strip()
            continue
        if raw_line.startswith("data:"):
            data_lines.append(raw_line[5:].lstrip())
            continue
        if raw_line == "" and data_lines:
            saw_sse = True
            usage = _parse_sse_event(event_name, data_lines, chunks, usage)
            event_name, data_lines = "message", []
    if data_lines:
        saw_sse = True
        usage = _parse_sse_event(event_name, data_lines, chunks, usage)
    return ("".join(chunks).strip(), usage) if saw_sse else None


def _extract_json_content(parsed: Any) -> str:
    if not isinstance(parsed, dict):
        return ""
    for key in ("content", "answer", "message"):
        val = parsed.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def parse_pgpt_response(body: bytes, content_type: str) -> tuple[str, ModelUsage]:
    text = body.decode("utf-8", errors="replace")
    if "text/event-stream" in content_type.lower() or "event:" in text or "data:" in text:
        sse_result = _parse_sse_body(text)
        if sse_result is not None and sse_result[0]:
            return sse_result
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        snippet = redact_text(text)[:_PROVIDER_SNIPPET_MAX]
        raise ModelGatewayError(
            "LLM_INVALID_RESPONSE",
            f"P-GPT returned non-JSON/non-SSE body: {snippet}",
        ) from exc
    content = _extract_json_content(parsed)
    if content:
        return content, ModelUsage(prompt_tokens=0, completion_tokens=0)
    raise ModelGatewayError("LLM_INVALID_RESPONSE", "P-GPT response JSON missing content.")


def _extract_model_id(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, Mapping):
        return ""
    for key in _MODEL_ID_KEYS:
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_pgpt_model_ids(payload: Any) -> list[str]:
    items: list[Any] = payload if isinstance(payload, list) else []
    if isinstance(payload, Mapping):
        for key in _LIST_CONTAINER_KEYS:
            val = payload.get(key)
            if isinstance(val, list):
                items = val
                break
    ids: list[str] = []
    for item in items:
        mid = _extract_model_id(item)
        if mid and mid not in ids:
            ids.append(mid)
    return ids


def _default_get(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise PoscoAuthError(f"Unsupported P-GPT URL: {url!r}")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    conn_cls = (
        http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    )
    conn = conn_cls(parsed.hostname, port=parsed.port, timeout=timeout)
    try:
        conn.request("GET", path, headers=dict(headers))
        resp = conn.getresponse()
        return int(resp.status), resp.read()
    except (http.client.HTTPException, TimeoutError, OSError) as exc:
        raise PoscoAuthError(f"Could not reach P-GPT endpoint: {exc}") from exc
    finally:
        conn.close()


def _decode_models_json(raw: bytes) -> list[str]:
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise PoscoAuthError("P-GPT models endpoint returned non-JSON response") from exc
    return _extract_pgpt_model_ids(payload)


def list_pgpt_models(
    base_url: str = "",
    api_key: str = "",
    *,
    fetch: FetchFn | None = None,
    session_manager: PoscoSessionManager | None = None,
) -> list[str]:
    """Fetch available chat model ids from POSCO P-GPT."""
    cleaned_base = (base_url or DEFAULT_POSCO_PGPT_BASE_URL).strip().rstrip("/")
    creds = resolve_posco_credentials(api_key)
    manager = session_manager or PoscoSessionManager()
    jwt_token, _ = manager.get_jwt_session(creds)
    headers = {
        "Accept": "*/*",
        "Authorization": f"Bearer {jwt_token}",
        "Origin": origin_for(cleaned_base),
    }
    url = f"{cleaned_base}/api/llm/models?functionId=chat"
    get_fn = fetch or _default_get
    status, raw = get_fn(url, headers, 20.0)
    if status in _AUTH_HTTP_STATUSES and not creds.jwt_token:
        manager.invalidate(creds.username)
        jwt_token, _ = manager.get_jwt_session(creds, force_refresh=True)
        headers["Authorization"] = f"Bearer {jwt_token}"
        status, raw = get_fn(url, headers, 20.0)
    if status != 200:
        raise PoscoAuthError(f"P-GPT models endpoint returned HTTP {status}")
    return _decode_models_json(raw)
