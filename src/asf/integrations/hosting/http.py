"""Minimal JSON-over-HTTPS transport and bounded streaming for hosting adapters."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, OpenerDirector, Request, build_opener

from asf.integrations.hosting.ports import HostingError

__all__ = ["HttpResponse", "Transport", "UrllibTransport", "JsonHttpClient"]

_MAX_REDIRECTS = 5
_CHUNK_BYTES = 8192
_AUTH_HEADERS = frozenset({"authorization", "private-token"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes


class Transport(Protocol):
    def __call__(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
    ) -> HttpResponse: ...


@dataclass(frozen=True)
class _HopSpec:
    method: str
    headers: Mapping[str, str]
    body: bytes | None = None
    max_bytes: int | None = None


def _no_redirect_handler() -> HTTPRedirectHandler:
    handler = HTTPRedirectHandler()
    handler.redirect_request = lambda *_args: None  # type: ignore[method-assign]
    return handler


def _validate_url_scheme(url: str) -> tuple[str, str]:
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https":
        return scheme, host
    if scheme == "http" and host in _LOOPBACK_HOSTS:
        return scheme, host
    raise HostingError(f"Refusing insecure non-HTTPS URL: {scheme}://{host}", retryable=False)


def _strip_auth_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() not in _AUTH_HEADERS}


def _read_bounded_tail(stream: Any, max_bytes: int | None) -> bytes:
    if max_bytes is None:
        return bytes(stream.read())
    chunks: deque[bytes] = deque()
    buffered = 0
    while True:
        chunk = stream.read(_CHUNK_BYTES)
        if not chunk:
            break
        chunks.append(chunk)
        buffered += len(chunk)
        while buffered - len(chunks[0]) >= max_bytes:
            buffered -= len(chunks.popleft())
    raw = b"".join(chunks)
    return raw[-max_bytes:] if len(raw) > max_bytes else raw


class UrllibTransport:
    """Real transport with explicit redirect handling, auth stripping, and bounded streaming."""

    def __init__(self, timeout_seconds: float = 30.0) -> None:
        self._timeout = timeout_seconds
        self._opener: OpenerDirector = build_opener(_no_redirect_handler())

    def __call__(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
    ) -> HttpResponse:
        return self._request_with_redirects(url, _HopSpec(method, headers, body))

    def stream(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        max_bytes: int | None = None,
    ) -> HttpResponse:
        return self._request_with_redirects(url, _HopSpec(method, headers, None, max_bytes))

    def _request_with_redirects(self, url: str, spec: _HopSpec) -> HttpResponse:
        _, initial_host = _validate_url_scheme(url)
        current_url = url
        current_headers = dict(spec.headers)
        visited: set[str] = set()
        for _ in range(_MAX_REDIRECTS + 1):
            if current_url in visited:
                raise HostingError("Redirect loop detected while contacting provider")
            visited.add(current_url)
            hop = _HopSpec(spec.method, current_headers, spec.body, spec.max_bytes)
            status, location, raw = self._single_hop(current_url, hop)
            if status not in (301, 302, 303, 307, 308) or not location:
                return HttpResponse(status=status, body=raw)
            next_url = urljoin(current_url, location)
            _, next_host = _validate_url_scheme(next_url)
            if next_host != initial_host:
                current_headers = _strip_auth_headers(current_headers)
            current_url = next_url
        raise HostingError("Too many redirects while contacting provider")

    def _single_hop(self, url: str, spec: _HopSpec) -> tuple[int, str | None, bytes]:
        request = Request(url, data=spec.body, method=spec.method, headers=dict(spec.headers))
        try:
            with self._opener.open(request, timeout=self._timeout) as resp:
                return (
                    resp.status,
                    resp.headers.get("Location"),
                    _read_bounded_tail(resp, spec.max_bytes),
                )
        except HTTPError as error:
            location = error.headers.get("Location") if error.headers else None
            if error.code in (301, 302, 303, 307, 308):
                return error.code, location, b""
            return error.code, None, _read_bounded_tail(error, spec.max_bytes)
        except URLError as error:
            raise HostingError(
                f"Could not reach the hosting provider: {error.reason}",
                retryable=True,
            ) from None


class JsonHttpClient:
    """JSON and bounded-text requests against one provider API base URL."""

    def __init__(
        self,
        base_url: str,
        headers: Mapping[str, str],
        transport: Transport | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._headers = dict(headers)
        self._transport = transport or UrllibTransport()

    def request(
        self,
        method: str,
        path: str,
        payload: Mapping[str, Any] | None = None,
    ) -> Any:
        body = json.dumps(dict(payload)).encode("utf-8") if payload is not None else None
        headers = dict(self._headers)
        if body is not None:
            headers["Content-Type"] = "application/json"
        response = self._transport(method, self._base + path, headers, body)
        if response.status >= 400:
            raise HostingError(
                _error_message(response),
                status=response.status,
                retryable=response.status == 429 or response.status >= 500,
            )
        if not response.body:
            return None
        try:
            return json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HostingError(
                f"Provider returned a non-JSON response (HTTP {response.status})",
                status=response.status,
            ) from None

    def request_text(self, method: str, path: str, *, max_bytes: int | None = None) -> str:
        """Issue an HTTP request and return the decoded UTF-8 text body."""
        if isinstance(self._transport, UrllibTransport):
            response = self._transport.stream(
                method, self._base + path, dict(self._headers), max_bytes=max_bytes
            )
        else:
            response = self._transport(method, self._base + path, dict(self._headers), None)
        if response.status >= 400:
            raise HostingError(
                _error_message(response),
                status=response.status,
                retryable=response.status == 429 or response.status >= 500,
            )
        body = (
            response.body[-max_bytes:]
            if max_bytes and len(response.body) > max_bytes
            else response.body
        )
        return body.decode("utf-8", errors="replace")


def _error_message(response: HttpResponse) -> str:
    try:
        data = json.loads(response.body.decode("utf-8"))
        if isinstance(data, dict) and data.get("message"):
            return str(data["message"])
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
    return f"Provider API returned HTTP {response.status}"
