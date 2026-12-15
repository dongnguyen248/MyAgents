"""POSCO EP Lite (one.posco.net) SSO login and P-GPT JWT session cache."""

from __future__ import annotations

import base64
import contextlib
import ctypes
import html
import http.client
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from asf.common.constants.llm import (
    DEFAULT_POSCO_LOGIN_PROC_URL,
    DEFAULT_POSCO_LOGIN_URL,
    DEFAULT_POSCO_PGPT_SSO_URL,
)

__all__ = [
    "PoscoAuthClient",
    "PoscoAuthError",
    "PoscoCredentials",
    "PoscoHttpClient",
    "PoscoHttpRequest",
    "PoscoHttpResponse",
    "PoscoSessionManager",
    "UrllibPoscoHttpClient",
    "decode_jwt_payload",
    "resolve_posco_credentials",
]

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/155.0.0.0 Safari/537.36 Edg/155.0.0.0"
)
_AUTH_TIMEOUT_SECONDS = 30.0
_JWT_EXPIRY_BUFFER_SECONDS = 60
_BOOT_DRIFT_TOLERANCE_SECONDS = 15
_MAX_LOGIN_HOPS = 8
_MAX_SSO_HOPS = 5
_MAX_HTTP_REDIRECTS = 8
_JWT_PARTS_COUNT = 3
_HTTP_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class PoscoAuthError(RuntimeError):
    """Raised when one.posco.net login or P-GPT JWT extraction fails."""


@dataclass(frozen=True)
class PoscoCredentials:
    username: str = ""
    password: str = ""
    jwt_token: str = ""


@dataclass(frozen=True)
class PoscoHttpRequest:
    method: str
    url: str
    data: bytes | None = None
    headers: Mapping[str, str] | None = None
    timeout_seconds: float = _AUTH_TIMEOUT_SECONDS


@dataclass(frozen=True)
class PoscoHttpResponse:
    status: int
    url: str
    headers: dict[str, str]
    body: bytes
    history_urls: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class PoscoHttpClient(Protocol):
    def send(self, req: PoscoHttpRequest) -> PoscoHttpResponse:
        """Executes an HTTP request, persisting cookies across calls."""
        ...

    def set_cookie(self, name: str, value: str, domain: str) -> None:
        """Sets a session cookie for the given domain."""
        ...


def _validate_http_url(url: str) -> tuple[str, str, int | None, str]:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise PoscoAuthError(f"Unsupported URL {url!r} for POSCO auth.")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return scheme, parsed.hostname, parsed.port, path


class UrllibPoscoHttpClient:
    """Cookie-aware HTTP client for POSCO SSO redirects."""

    def __init__(self) -> None:
        self._cookies: dict[str, str] = {}
        self._base_headers = {
            "User-Agent": _DEFAULT_USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
        }

    def set_cookie(self, name: str, value: str, domain: str) -> None:
        self._cookies[name] = value

    def _store_set_cookies(self, msg: http.client.HTTPMessage) -> None:
        for raw in msg.get_all("Set-Cookie") or []:
            parsed: SimpleCookie = SimpleCookie()
            parsed.load(raw)
            for name, morsel in parsed.items():
                self._cookies[name] = morsel.value

    def _single_hop(self, req: PoscoHttpRequest) -> tuple[int, dict[str, str], bytes]:
        scheme, host, port, path = _validate_http_url(req.url)
        merged = {**self._base_headers, **(dict(req.headers) if req.headers else {})}
        if self._cookies:
            merged["Cookie"] = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
        conn_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(host, port=port, timeout=req.timeout_seconds)
        try:
            conn.request(req.method, path, body=req.data, headers=merged)
            resp = conn.getresponse()
            raw = resp.read()
            self._store_set_cookies(resp.msg)
            resp_headers = {str(k).lower(): str(v) for k, v in resp.getheaders()}
            return int(resp.status), resp_headers, raw
        except (http.client.HTTPException, TimeoutError, OSError) as exc:
            raise PoscoAuthError(f"POSCO SSO request failed: {exc}") from exc
        finally:
            conn.close()

    def send(self, req: PoscoHttpRequest) -> PoscoHttpResponse:
        visited: list[str] = [req.url]
        current = req
        status = 0
        resp_headers: dict[str, str] = {}
        raw = b""
        for _ in range(_MAX_HTTP_REDIRECTS):
            status, resp_headers, raw = self._single_hop(current)
            location = resp_headers.get("location", "")
            if status not in _HTTP_REDIRECT_STATUSES or not location:
                break
            next_url = urljoin(current.url, location)
            visited.append(next_url)
            current = PoscoHttpRequest(
                method="GET",
                url=next_url,
                timeout_seconds=req.timeout_seconds,
            )
        return PoscoHttpResponse(
            status=status,
            url=current.url,
            headers=resp_headers,
            body=raw,
            history_urls=tuple(visited),
        )


def decode_jwt_payload(token: str) -> dict[str, Any]:
    """Decode the payload section of a JWT without verifying its signature."""
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    payload_b64 = parts[1]
    padding = "=" * (-len(payload_b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload_b64 + padding)
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _looks_like_jwt(value: str) -> bool:
    parts = value.split(".")
    return len(parts) == _JWT_PARTS_COUNT and all(parts)


def resolve_posco_credentials(api_key: str = "") -> PoscoCredentials:
    """Resolve POSCO username/password or raw JWT from api_key or environment."""
    cleaned = api_key.strip()
    if cleaned and ":" not in cleaned and cleaned.lower() != "env" and _looks_like_jwt(cleaned):
        return PoscoCredentials(jwt_token=cleaned)
    if ":" in cleaned:
        username, password = cleaned.split(":", 1)
        if username.strip() and password:
            return PoscoCredentials(username=username.strip(), password=password)
    env_user = os.environ.get("POSCO_USERNAME", "").strip()
    env_pass = os.environ.get("POSCO_PASSWORD", "")
    if env_user and env_pass:
        return PoscoCredentials(username=env_user, password=env_pass)
    raise PoscoAuthError(
        "POSCO credentials missing: set apiKey as 'username:password' (or a JWT) "
        "or set POSCO_USERNAME and POSCO_PASSWORD in the environment."
    )


def _extract_form_action(form_attrs: str, form_body: str, full_text: str) -> str:
    action_m = re.search(r'action=["\']([^"\']*)["\']', form_attrs, flags=re.IGNORECASE)
    raw_action = action_m.group(1).strip() if action_m else ""
    js_action = re.search(r'\.action\s*=\s*["\']([^"\']+)["\']', full_text, flags=re.IGNORECASE)
    if js_action:
        return js_action.group(1).strip()
    if raw_action:
        return raw_action
    redir_m = re.search(
        r'<input[^>]*id=["\']redir_url["\'][^>]*(?:title|value)=["\']([^"\']+)["\']',
        form_body,
        flags=re.IGNORECASE,
    )
    return redir_m.group(1).strip() if redir_m else ""


def _extract_form_inputs(form_body: str) -> dict[str, str]:
    form_data: dict[str, str] = {}
    for inp in re.finditer(
        r'<input[^>]*name=["\']([^"\']+)["\'][^>]*>',
        form_body,
        flags=re.IGNORECASE,
    ):
        name = inp.group(1)
        val_m = re.search(r'value=["\']([^"\']*)["\']', inp.group(0), flags=re.IGNORECASE)
        form_data[name] = html.unescape(val_m.group(1)) if val_m else ""
    return form_data


def _extract_js_or_meta_target(text: str) -> str | None:
    js_redir = re.search(
        r'(?:window\.)?(?:top\.)?location(?:\.href)?\s*=\s*["\']([^"\']+)["\']'
        r'|location\.replace\(\s*["\']([^"\']+)["\']\s*\)',
        text,
        flags=re.IGNORECASE,
    )
    if js_redir:
        target = js_redir.group(1) or js_redir.group(2)
        if target and not target.startswith("javascript:"):
            return html.unescape(target)
    meta_redir = re.search(
        r'<meta[^>]*http-equiv=["\']refresh["\'][^>]*content=["\'][^"\']*url=([^"\';\s]+)["\']',
        text,
        flags=re.IGNORECASE,
    )
    return html.unescape(meta_redir.group(1)) if meta_redir else None


class PoscoAuthClient:
    """Logs into one.posco.net and extracts the P-GPT JWT token."""

    def __init__(
        self,
        http_client: PoscoHttpClient | None = None,
        timeout_seconds: float = _AUTH_TIMEOUT_SECONDS,
    ) -> None:
        self.http = http_client or UrllibPoscoHttpClient()
        self.timeout_seconds = timeout_seconds

    def login(self, username: str, password: str) -> PoscoHttpResponse:
        if not username or not password:
            raise PoscoAuthError("POSCO_USERNAME and POSCO_PASSWORD must not be empty.")
        with contextlib.suppress(PoscoAuthError):
            self.http.send(
                PoscoHttpRequest(
                    "GET", DEFAULT_POSCO_LOGIN_URL, timeout_seconds=self.timeout_seconds
                )
            )
        self.http.set_cookie("logintm2", str(int(time.time() * 1000)), ".posco.net")
        form_bytes = urlencode({"username": username, "password": password}).encode("utf-8")
        resp = self.http.send(
            PoscoHttpRequest(
                method="POST",
                url=DEFAULT_POSCO_LOGIN_PROC_URL,
                data=form_bytes,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Origin": "https://one.posco.net",
                    "Referer": DEFAULT_POSCO_LOGIN_URL,
                },
                timeout_seconds=self.timeout_seconds,
            )
        )
        resp = self._follow_html_redirects(resp, max_hops=_MAX_LOGIN_HOPS)
        if "login_proc.jsp" in resp.text or "Please input" in resp.text:
            raise PoscoAuthError(
                "POSCO login failed: returned to login page. Check username/password."
            )
        return resp

    def get_pgpt_session(self, ep_resp: PoscoHttpResponse) -> tuple[str, dict[str, Any]]:
        sso_url = self._extract_pgpt_sso_url(ep_resp.text) or DEFAULT_POSCO_PGPT_SSO_URL
        pgpt_resp = self.http.send(
            PoscoHttpRequest(
                method="GET",
                url=sso_url,
                headers={"Referer": ep_resp.url},
                timeout_seconds=self.timeout_seconds,
            )
        )
        pgpt_resp = self._follow_html_redirects(pgpt_resp, max_hops=_MAX_SSO_HOPS)
        jwt_token = self._find_jwt_in_response(pgpt_resp)
        if not jwt_token:
            raise PoscoAuthError(
                f"Could not extract P-GPT JWT token after SSO (final URL: {pgpt_resp.url})."
            )
        return jwt_token, decode_jwt_payload(jwt_token)

    def _follow_html_redirects(self, resp: PoscoHttpResponse, max_hops: int) -> PoscoHttpResponse:
        for _ in range(max_hops):
            text = resp.text
            if self._is_terminal_page(text, resp.url):
                break
            next_resp = self._follow_form_hop(text, resp.url)
            if next_resp is not None:
                resp = next_resp
                continue
            target = _extract_js_or_meta_target(text)
            if target is None:
                break
            next_url = urljoin(resp.url, target)
            resp = self.http.send(
                PoscoHttpRequest("GET", next_url, timeout_seconds=self.timeout_seconds)
            )
        return resp

    @staticmethod
    def _is_terminal_page(text: str, url: str) -> bool:
        return (
            "windowOpenAppsArray" in text
            or "main_V2.html" in url
            or "login_proc.jsp" in text
            or "login.jsp" in url
        )

    def _follow_form_hop(self, text: str, base_url: str) -> PoscoHttpResponse | None:
        form_match = re.search(r"<form([^>]*)>(.*?)</form>", text, flags=re.IGNORECASE | re.DOTALL)
        has_submit = bool(re.search(r"\.submit\s*\(", text, flags=re.IGNORECASE))
        if not form_match or not has_submit:
            return None
        form_attrs, form_body = form_match.group(1), form_match.group(2)
        if "logout" in form_attrs.lower():
            return None
        raw_action = _extract_form_action(form_attrs, form_body, text)
        if not raw_action or "login_proc.jsp" in raw_action:
            return None
        if "userlogindate" in text:
            now_ms = str(int(time.time() * 1000))
            self.http.set_cookie("userlogindate", now_ms, ".posco.net")
            self.http.set_cookie("logintm", now_ms, ".posco.net")
        action_url = urljoin(base_url, html.unescape(raw_action))
        encoded = urlencode(_extract_form_inputs(form_body)).encode("utf-8")
        return self.http.send(
            PoscoHttpRequest(
                method="POST",
                url=action_url,
                data=encoded,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Referer": base_url,
                },
                timeout_seconds=self.timeout_seconds,
            )
        )

    @staticmethod
    def _extract_pgpt_sso_url(page_html: str) -> str | None:
        match = re.search(
            r"appUrlArray\.push\(\s*['\"]([^'\"]*aigpt\.posco\.net[^'\"]*)['\"]\s*\)",
            page_html,
        )
        return html.unescape(match.group(1)) if match else None

    @staticmethod
    def _find_jwt_in_response(resp: PoscoHttpResponse) -> str:
        for url in [resp.url, *resp.history_urls]:
            q_val = parse_qs(urlparse(url).query).get("q", [""])[0]
            if q_val and q_val.count(".") >= 2:
                return q_val
        match = re.search(
            r"https?://aigpt\.posco\.net/[^\s\"'<>\\]+?\?[^\s\"'<>\\]*\bq="
            r"([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)",
            resp.text,
        )
        return match.group(1) if match else ""


def _boot_timestamp() -> int | None:
    if os.name != "nt":
        return None
    try:
        uptime_ms = ctypes.windll.kernel32.GetTickCount64()
        return int(time.time() - (uptime_ms / 1000.0))
    except Exception:
        return None


def _is_boot_valid(cached_boot: Any) -> bool:
    current_boot = _boot_timestamp()
    if current_boot is None or cached_boot is None:
        return True
    return abs(current_boot - int(cached_boot)) <= _BOOT_DRIFT_TOLERANCE_SECONDS


def _is_jwt_expired(payload: Mapping[str, Any]) -> bool:
    exp = payload.get("exp")
    return isinstance(exp, (int, float)) and time.time() >= (exp - _JWT_EXPIRY_BUFFER_SECONDS)


class PoscoSessionManager:
    """Thread-safe POSCO P-GPT JWT provider with temp-dir session caching."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        http_client: PoscoHttpClient | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._cache_dir = cache_dir or (Path(tempfile.gettempdir()) / "asf-posco-pgpt")
        self._http_client = http_client

    def _cache_file(self, username: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in username)
        return self._cache_dir / f"session_{safe}.json"

    def invalidate(self, username: str) -> None:
        if not username:
            return
        with self._lock:
            path = self._cache_file(username)
            with contextlib.suppress(OSError):
                if path.exists():
                    path.unlink()

    def get_jwt_session(
        self,
        credentials: PoscoCredentials,
        *,
        force_refresh: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        if credentials.jwt_token:
            return credentials.jwt_token, decode_jwt_payload(credentials.jwt_token)
        with self._lock:
            if not force_refresh:
                cached = self._load_cached(credentials.username)
                if cached is not None:
                    return cached
            auth = PoscoAuthClient(http_client=self._http_client)
            ep_resp = auth.login(credentials.username, credentials.password)
            jwt_token, payload = auth.get_pgpt_session(ep_resp)
            self._save_cached(credentials.username, jwt_token, payload)
            return jwt_token, payload

    def _load_cached(self, username: str) -> tuple[str, dict[str, Any]] | None:
        path = self._cache_file(username)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict) or data.get("username") != username:
            return None
        if not _is_boot_valid(data.get("boot_time")):
            return None
        token = str(data.get("jwt_token") or "")
        payload = data.get("jwt_payload")
        if not token or not isinstance(payload, dict) or _is_jwt_expired(payload):
            return None
        return token, payload

    def _save_cached(self, username: str, token: str, payload: dict[str, Any]) -> None:
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        data = {
            "username": username,
            "saved_at": int(time.time()),
            "boot_time": _boot_timestamp(),
            "jwt_token": token,
            "jwt_payload": payload,
        }
        self._cache_file(username).write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
