"""Operator-token authentication and Host/Origin guard for the dashboard API.

The API can approve gates, redirect model traffic and delete projects, so a
request has to prove it comes from the operator of this machine. Three checks
run before any route: the Host header must name a loopback host (which rejects
a DNS-rebinding page), an unsafe method must not carry a foreign Origin, and the
request must present the operator token.

Posture: the guard is installed only when a token is configured. The demo entry
point always configures one (from ``ASF_OPERATOR_TOKEN`` or the token file), so
a served backend is never open; ``create_app(service)`` without a token keeps
the previous behaviour for embedders and tests.

The two server-sent-event paths also accept ``?token=`` because the browser's
``EventSource`` cannot send headers; no other path accepts a query token.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from asf.common.private_file import enforce_private, write_private_text

__all__ = [
    "OPERATOR_ENV_VAR",
    "GuardPolicy",
    "OPERATOR_FILE_NAME",
    "OPERATOR_ENV_VAR",
    "header_token",
    "install_api_guard",
    "prepare_operator_token",
    "read_or_create_token_file",
    "resolve_operator_token",
    "token_matches",
]

OPERATOR_ENV_VAR = "ASF_OPERATOR_TOKEN"
OPERATOR_FILE_NAME = "operator_token"
TOKEN_BYTES = 32
_BEARER_PREFIX = "bearer "

DEFAULT_ALLOWED_HOSTS = ("127.0.0.1", "localhost", "::1", "testserver")
DEFAULT_ALLOWED_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
SSE_PATHS = frozenset({"/events", "/map/events"})
EXEMPT_PATHS = frozenset({"/health"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CROSS_SITE = "cross-site"


@dataclass(frozen=True)
class GuardPolicy:
    """What the guard accepts: the token, the loopback hosts and the origins."""

    token: str
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS
    sse_paths: frozenset[str] = SSE_PATHS

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> GuardPolicy | None:
        """The policy for the current environment, or None when no token is set."""
        source = os.environ if environ is None else environ
        token = (source.get(OPERATOR_ENV_VAR) or "").strip()
        return cls(token=token) if token else None


def header_token(request: Request) -> str:
    """The token a request carries in a header: Bearer or X-Operator-Token."""
    authorization = request.headers.get("authorization") or ""
    if authorization.lower().startswith(_BEARER_PREFIX):
        return authorization[len(_BEARER_PREFIX) :].strip()
    return (request.headers.get("x-operator-token") or "").strip()


def token_matches(presented: str, expected: str) -> bool:
    """Constant-time token comparison over fixed-length digests."""
    if not presented or not expected:
        return False
    return hmac.compare_digest(_digest(presented), _digest(expected))


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _rejection(status: HTTPStatus, detail: str) -> JSONResponse:
    return JSONResponse(status_code=int(status), content={"detail": detail})


def _host_name(value: str) -> str:
    host = value.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end != -1 else host.strip("[]")
    return host.split(":", 1)[0]


def _check_host(request: Request, policy: GuardPolicy) -> JSONResponse | None:
    if _host_name(request.headers.get("host") or "") in policy.allowed_hosts:
        return None
    return _rejection(HTTPStatus.BAD_REQUEST, "Invalid host header")


def _check_origin(request: Request, policy: GuardPolicy) -> JSONResponse | None:
    if request.method in SAFE_METHODS:
        return None
    if (request.headers.get("sec-fetch-site") or "").strip().lower() == CROSS_SITE:
        return _rejection(HTTPStatus.FORBIDDEN, "Cross-site request rejected")
    origin = (request.headers.get("origin") or "").rstrip("/").lower()
    if origin and origin not in {allowed.lower() for allowed in policy.allowed_origins}:
        return _rejection(HTTPStatus.FORBIDDEN, "Origin not allowed")
    return None


def _presented_token(request: Request, policy: GuardPolicy) -> str:
    if request.method in SAFE_METHODS and request.url.path in policy.sse_paths:
        query_token = (request.query_params.get("token") or "").strip()
        if query_token:
            return query_token
    return header_token(request)


def _check_token(request: Request, policy: GuardPolicy) -> JSONResponse | None:
    presented = _presented_token(request, policy)
    if not presented:
        return _rejection(HTTPStatus.UNAUTHORIZED, "Missing operator token")
    if not token_matches(presented, policy.token):
        return _rejection(HTTPStatus.FORBIDDEN, "Invalid operator token")
    return None


def _evaluate(request: Request, policy: GuardPolicy) -> JSONResponse | None:
    if request.method == "OPTIONS" or request.url.path in EXEMPT_PATHS:
        return None
    return (
        _check_host(request, policy)
        or _check_origin(request, policy)
        or _check_token(request, policy)
    )


def install_api_guard(app: FastAPI, policy: GuardPolicy) -> None:
    """Reject requests that fail the host, origin or token check.

    Call this before ``add_middleware(CORSMiddleware, ...)`` so CORS stays the
    outermost layer: preflight then never reaches the guard, and a rejected
    request still carries the CORS headers the dashboard needs to read the error.
    """

    @app.middleware("http")
    async def guard(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        rejection = _evaluate(request, policy)
        if rejection is not None:
            return rejection
        return await call_next(request)


def read_or_create_token_file(path: Path) -> str:
    """Read the operator token from ``path``, creating it private when absent."""
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            enforce_private(path)
            return token
    token = secrets.token_urlsafe(TOKEN_BYTES)
    write_private_text(path, token + "\n")
    return token


def resolve_operator_token(path: Path | None = None) -> str:
    """Environment first, then the token file; empty when neither is configured."""
    token = (os.environ.get(OPERATOR_ENV_VAR) or "").strip()
    if token:
        return token
    if path is None:
        return ""
    return read_or_create_token_file(path)


def prepare_operator_token(data_dir: Path) -> tuple[str, str]:
    """The token for this run, plus a label saying where it came from."""
    path = data_dir / OPERATOR_FILE_NAME
    token = resolve_operator_token(path)
    origin = OPERATOR_ENV_VAR if (os.environ.get(OPERATOR_ENV_VAR) or "").strip() else str(path)
    return token, origin
