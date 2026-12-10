"""POSCO P-GPT (aigpt.posco.net) ModelGateway adapter."""

from __future__ import annotations

import os
import random
import time
import urllib.error
import uuid
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from asf.agents._shared.security import redact_text
from asf.common.constants.llm import (
    DEFAULT_LLM_MAX_RETRIES,
    DEFAULT_POSCO_PGPT_BASE_URL,
    DEFAULT_POSCO_PGPT_ROOM_ID,
    DEFAULT_POSCO_PGPT_TIMEOUT_SECONDS,
)
from asf.contracts.models import ModelMessage, ModelRequest, ModelResponse
from asf.integrations.llm_trace import (
    AttemptLog,
    log_llm_attempt,
    log_llm_retry,
    write_llm_trace,
)
from asf.integrations.openai_compatible import HttpTransport, UrlLibTransport
from asf.integrations.posco_auth import (
    PoscoAuthError,
    PoscoCredentials,
    PoscoSessionManager,
    resolve_posco_credentials,
)
from asf.integrations.posco_pgpt_codec import (
    encode_multipart_contentlist,
    list_pgpt_models,
    origin_for,
    parse_pgpt_response,
)
from asf.integrations.retry import (
    backoff_delay,
    effective_timeout,
    http_error_code,
    parse_retry_after,
)
from asf.models.errors import ModelGatewayError

__all__ = [
    "PoscoPgptConfig",
    "PoscoPgptGateway",
    "list_pgpt_models",
]

_TRANSIENT_HTTP_STATUSES = {429, 500, 502, 503, 504}
_AUTH_HTTP_STATUSES = {401, 403}
_ROOM_FALLBACK_STATUSES = {400, 404, 500}
_DERIVED_ROOM_BASE = 9_000_000
_DERIVED_ROOM_SPAN = 900_000
_PROVIDER_SNIPPET_MAX = 240


@dataclass(frozen=True)
class PoscoPgptConfig:
    base_url: str = DEFAULT_POSCO_PGPT_BASE_URL
    model: str = "gpt-5.2"
    api_key: str = ""
    room_id: str = ""
    category: str = ""
    email: str = ""
    timeout_seconds: float = DEFAULT_POSCO_PGPT_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_LLM_MAX_RETRIES
    extra_headers: Mapping[str, str] | None = None
    transport: HttpTransport | None = None
    session_manager: PoscoSessionManager | None = None


@dataclass(frozen=True)
class _AttemptRecord:
    request: ModelRequest
    attempt: int
    duration_s: float
    in_chars: int
    out_chars: int
    outcome: str
    url: str
    headers: Mapping[str, str]
    req_body: bytes
    status: int | None = None
    resp_body: bytes | None = None
    error: str | None = None


@dataclass
class _RetryState:
    creds: PoscoCredentials
    model: str
    prompt: str
    timeout: float
    jwt_token: str
    jwt_payload: dict[str, Any]
    room_id: str
    is_derived_room: bool
    refreshed_auth: bool = False
    fell_back_room: bool = False


@dataclass(frozen=True)
class _HttpOutcome:
    attempt: int
    total: int
    duration: float
    url: str
    headers: Mapping[str, str]
    req_body: bytes
    status: int
    resp_headers: Mapping[str, str]
    resp_body: bytes


def _format_prompt(messages: Sequence[ModelMessage]) -> str:
    if len(messages) == 1:
        return messages[0].content
    return "\n\n".join(f"[{msg.role.upper()}]\n{msg.content}" for msg in messages)


def _resolve_room_id(request: ModelRequest, config: PoscoPgptConfig) -> tuple[str, bool]:
    param_room = request.parameters.get("room_id")
    if param_room is not None and str(param_room).strip():
        return str(param_room).strip(), False
    if config.room_id.strip():
        return config.room_id.strip(), False
    env_room = os.environ.get("POSCO_PGPT_ROOM_ID", "").strip()
    if env_room:
        return env_room, False
    req_id = str(request.metadata.get("requestId") or "").strip()
    agent_id = str(request.metadata.get("agentId") or "agent").strip()
    if req_id:
        digest = zlib.crc32(f"{agent_id}:{req_id}".encode())
        return str(_DERIVED_ROOM_BASE + (digest % _DERIVED_ROOM_SPAN)), True
    return DEFAULT_POSCO_PGPT_ROOM_ID, False


class PoscoPgptGateway:
    """ModelGateway adapter for POSCO P-GPT via one.posco.net SSO."""

    def __init__(self, config: PoscoPgptConfig) -> None:
        self.config = config
        self.base_url = (config.base_url or DEFAULT_POSCO_PGPT_BASE_URL).strip().rstrip("/")
        self.transport: HttpTransport = config.transport or UrlLibTransport()
        self.session_manager = config.session_manager or PoscoSessionManager()

    def complete(self, request: ModelRequest) -> ModelResponse:
        creds = self._resolve_credentials()
        jwt_token, jwt_payload = self._get_session(creds, force_refresh=False)
        model = (request.model or self.config.model or "gpt-5.2").strip()
        prompt = _format_prompt(request.messages)
        room_id, is_derived = _resolve_room_id(request, self.config)
        timeout = effective_timeout(self.config.timeout_seconds, request)
        state = _RetryState(
            creds, model, prompt, timeout, jwt_token, jwt_payload, room_id, is_derived
        )
        return self._run_attempts(request, state)

    def _resolve_credentials(self) -> PoscoCredentials:
        try:
            return resolve_posco_credentials(self.config.api_key)
        except PoscoAuthError as exc:
            raise ModelGatewayError("INTEGRATION_UNAVAILABLE", str(exc)) from exc

    def _get_session(
        self, creds: PoscoCredentials, *, force_refresh: bool
    ) -> tuple[str, dict[str, Any]]:
        try:
            return self.session_manager.get_jwt_session(creds, force_refresh=force_refresh)
        except PoscoAuthError as exc:
            raise ModelGatewayError("INTEGRATION_UNAVAILABLE", str(exc)) from exc

    def _resolve_category_and_email(self, jwt_payload: Mapping[str, Any]) -> tuple[str, str]:
        compcd = str(jwt_payload.get("compcd") or "363")
        loginid = str(jwt_payload.get("loginid") or "")
        category = (
            self.config.category.strip()
            or os.environ.get("POSCO_PGPT_CATEGORY", "").strip()
            or f"GENERAL-{compcd}"
        )
        email = (
            self.config.email.strip()
            or os.environ.get("POSCO_PGPT_EMAIL", "").strip()
            or (f"{loginid}@posco.net" if loginid else "")
        )
        return category, email

    def _build_payload(self, state: _RetryState) -> list[dict[str, Any]]:
        category, email = self._resolve_category_and_email(state.jwt_payload)
        return [
            {
                "userPrompt": state.prompt,
                "roomId": str(state.room_id),
                "programId": "P-GPT",
                "category": category,
                "documentId": category,
                "documentList": [],
                "ecmFileList": [],
                "spoFileList": [],
                "promptImprovement": False,
                "modelName": state.model,
                "apiId": "/general",
                "pdfModuleId": "GENERAL",
                "teamsUserEmail": email,
                "imageSources": [],
            }
        ]

    def _post_once(
        self, request: ModelRequest, state: _RetryState, attempt: int, total: int
    ) -> _HttpOutcome | None:
        url = f"{self.base_url}/chat/send"
        body_bytes, content_type = encode_multipart_contentlist(self._build_payload(state))
        headers = self._request_headers(state.jwt_token, content_type)
        started = time.monotonic()
        try:
            status, resp_headers, resp_body = self.transport.post(
                url, headers=headers, body=body_bytes, timeout_seconds=state.timeout
            )
        except (TimeoutError, OSError, urllib.error.URLError) as exc:
            dur = time.monotonic() - started
            meta = (dur, url, headers, body_bytes, str(exc))
            self._handle_transport_error(
                self._err_record(request, state, attempt, meta), total, exc
            )
            return None
        dur = time.monotonic() - started
        return _HttpOutcome(
            attempt, total, dur, url, headers, body_bytes, status, resp_headers, resp_body
        )

    @staticmethod
    def _err_record(
        request: ModelRequest,
        state: _RetryState,
        attempt: int,
        meta: tuple[float, str, Mapping[str, str], bytes, str],
    ) -> _AttemptRecord:
        dur, url, headers, body_bytes, err = meta
        return _AttemptRecord(
            request, attempt, dur, len(state.prompt), 0, "", url, headers, body_bytes, error=err
        )

    def _run_attempts(self, request: ModelRequest, state: _RetryState) -> ModelResponse:
        total = max(self.config.max_retries, 0) + 1
        for attempt in range(1, total + 1):
            out = self._post_once(request, state, attempt, total)
            if out is None:
                continue
            if self._should_refresh_auth(out.status, state):
                continue
            if self._should_fallback_room(out.status, state):
                continue
            if out.status == 200:
                return self._build_success_response(request, state, out)
            self._handle_http_failure(request, state, out)
        raise ModelGatewayError("INTEGRATION_UNAVAILABLE", "P-GPT retries exhausted.")

    def _build_success_response(
        self, request: ModelRequest, state: _RetryState, out: _HttpOutcome
    ) -> ModelResponse:
        content, usage = parse_pgpt_response(
            out.resp_body, out.resp_headers.get("content-type", "")
        )
        self._record_attempt(
            _AttemptRecord(
                request,
                out.attempt,
                out.duration,
                len(state.prompt),
                len(content),
                "ok",
                out.url,
                out.headers,
                out.req_body,
                200,
                out.resp_body,
            )
        )
        return ModelResponse(content=content, model=state.model, usage=usage, finish_reason="stop")

    def _should_refresh_auth(self, status: int, state: _RetryState) -> bool:
        if status not in _AUTH_HTTP_STATUSES or state.refreshed_auth or state.creds.jwt_token:
            return False
        state.refreshed_auth = True
        self.session_manager.invalidate(state.creds.username)
        state.jwt_token, state.jwt_payload = self._get_session(state.creds, force_refresh=True)
        return True

    @staticmethod
    def _should_fallback_room(status: int, state: _RetryState) -> bool:
        if (
            status not in _ROOM_FALLBACK_STATUSES
            or not state.is_derived_room
            or state.fell_back_room
        ):
            return False
        state.fell_back_room = True
        state.room_id = DEFAULT_POSCO_PGPT_ROOM_ID
        state.is_derived_room = False
        return True

    def _handle_transport_error(self, rec: _AttemptRecord, total: int, exc: Exception) -> None:
        outcome = "timeout" if isinstance(exc, TimeoutError) else "network_error"
        self._record_attempt(
            _AttemptRecord(
                rec.request,
                rec.attempt,
                rec.duration_s,
                rec.in_chars,
                0,
                outcome,
                rec.url,
                rec.headers,
                rec.req_body,
                error=str(exc),
            )
        )
        if rec.attempt >= total:
            code = "LLM_TIMEOUT" if isinstance(exc, TimeoutError) else "INTEGRATION_UNAVAILABLE"
            raise ModelGatewayError(code, f"P-GPT request failed: {exc}") from exc
        delay = backoff_delay(rec.attempt - 1, retry_after=None, rand=random.uniform)
        log_llm_retry(rec.request.metadata, attempt=rec.attempt, reason=outcome, backoff_s=delay)
        time.sleep(delay)

    def _handle_http_failure(
        self, request: ModelRequest, state: _RetryState, out: _HttpOutcome
    ) -> None:
        outcome = f"http_{out.status}"
        rec = _AttemptRecord(
            request,
            out.attempt,
            out.duration,
            len(state.prompt),
            len(out.resp_body),
            outcome,
            out.url,
            out.headers,
            out.req_body,
            out.status,
            out.resp_body,
        )
        self._record_attempt(rec)
        if out.status in _TRANSIENT_HTTP_STATUSES and out.attempt < out.total:
            retry_after = parse_retry_after(out.resp_headers)
            delay = backoff_delay(out.attempt - 1, retry_after=retry_after, rand=random.uniform)
            log_llm_retry(request.metadata, attempt=out.attempt, reason=outcome, backoff_s=delay)
            time.sleep(delay)
            return
        snippet = redact_text(out.resp_body.decode("utf-8", "replace"))[:_PROVIDER_SNIPPET_MAX]
        raise ModelGatewayError(http_error_code(out.status), f"P-GPT HTTP {out.status}: {snippet}")

    def _request_headers(self, jwt_token: str, content_type: str) -> dict[str, str]:
        headers = {
            "Accept": "*/*",
            "Authorization": f"Bearer {jwt_token}",
            "Origin": origin_for(self.base_url),
            "Content-Type": content_type,
            "X-PGPT-Request-Id": str(uuid.uuid4()),
            "X-PGPT-Run-Protocol": "1",
        }
        if self.config.extra_headers:
            headers.update(self.config.extra_headers)
        return headers

    @staticmethod
    def _record_attempt(rec: _AttemptRecord) -> None:
        log_llm_attempt(
            rec.request.metadata,
            AttemptLog(
                attempt=rec.attempt,
                duration_s=rec.duration_s,
                in_chars=rec.in_chars,
                out_chars=rec.out_chars,
                outcome=rec.outcome,
            ),
        )
        write_llm_trace(
            metadata=rec.request.metadata,
            attempt=rec.attempt,
            request_info={"url": rec.url, "headers": rec.headers, "bodyChars": len(rec.req_body)},
            response_info={
                "status": rec.status,
                "durationSeconds": rec.duration_s,
                "bodyChars": len(rec.resp_body or b""),
                "error": rec.error,
            },
        )
