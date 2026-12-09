"""OpenAI-compatible chat-completions gateway for the ModelGateway port.

One adapter covers every provider that speaks the OpenAI chat API:
OpenAI itself, GitHub Models (``https://models.github.ai/inference``,
authenticated with a GitHub token), and any custom/self-hosted
endpoint with the same shape. Note this is *not* the Muse
editor API — that is a separate OAuth-based surface with no stable
public contract; GitHub Models is the API-key route to GitHub-hosted
models.

The transport is injectable, so tests never touch the network.
"""

from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any, NoReturn, Protocol

from asf.agents._shared.security import redact_text
from asf.common.constants.llm import (
    DEFAULT_LLM_MAX_RETRIES,
    DEFAULT_LLM_TIMEOUT_SECONDS,
    DEFAULT_MAX_OUTPUT_TOKENS,
)
from asf.contracts.models import ModelRequest, ModelResponse, ModelUsage
from asf.integrations.llm_trace import AttemptLog, log_llm_attempt, log_llm_retry, write_llm_trace
from asf.integrations.retry import (
    backoff_delay,
    effective_timeout,
    http_error_code,
    is_context_too_long,
    is_model_not_supported,
    parse_retry_after,
)
from asf.models.errors import ModelGatewayError

__all__ = [
    "DEFAULT_MAX_TOKENS",
    "HttpTransport",
    "OpenAICompatibleGateway",
    "UrlLibTransport",
]

# Transient failures (timeouts, connection errors, HTTP 429/5xx) are
# retried with exponential backoff, mirroring the Gemini gateway: a
# momentary provider stall should cost seconds, not the agent step —
# through a session proxy, stalls of a few seconds are routine.
DEFAULT_MAX_RETRIES = DEFAULT_LLM_MAX_RETRIES

# Always send an explicit output cap. When the field is absent,
# providers — and especially session proxies such as Copilot's —
# apply their own small defaults, and long agent documents (specs,
# plans, changesets) come back truncated mid-document and fail the
# agents' output contracts. 16384 fits the output limits of every
# model ASF is used with; a request may override it via the
# ``max_tokens`` model parameter.
DEFAULT_MAX_TOKENS = DEFAULT_MAX_OUTPUT_TOKENS

# Cap for the provider's own error message when it is carried in
# error details (providerMessage): long enough to hold the actual
# diagnosis, short enough for a run record and a banner line.
_PROVIDER_MESSAGE_MAX = 240


#: Length cap for the conversation key sent as ``user``.
_CONVERSATION_KEY_MAX = 64


def conversation_key(metadata: Mapping[str, Any]) -> str | None:
    """The ``user`` value that lets a provider keep one thread per agent step.

    A chat-UI bridge (muse2api) continues a browser conversation only
    for a non-empty ``user``; without one every request is a fresh
    thread, so a repair turn re-sends the whole prompt and the model
    answers it as a new question. Agents already name the step, so the
    key is ``agentId:requestId``: the retry of one step continues its own
    thread, and two steps never share one. OpenAI itself only reads
    ``user`` for abuse monitoring.
    """
    agent = metadata.get("agentId")
    run = metadata.get("requestId")
    if not isinstance(agent, str) or not isinstance(run, str):
        return None
    key = f"{agent.strip()}:{run.strip()}"[: max(_CONVERSATION_KEY_MAX, 0)]
    return key if key != ":" else None


class HttpTransport(Protocol):
    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
    ) -> tuple[int, Mapping[str, str], bytes]:
        """POSTs and returns (status, headers, body).

        HTTP errors are statuses, not exceptions. Header names are
        lowercased so callers can look up e.g. ``retry-after``
        reliably.
        """
        ...


class UrlLibTransport:
    """Default transport (urllib)."""

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
    ) -> tuple[int, Mapping[str, str], bytes]:
        request = urllib.request.Request(
            url,
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                return (
                    response.status,
                    _lower_headers(response.headers),
                    response.read(),
                )
        except urllib.error.HTTPError as error:
            return error.code, _lower_headers(error.headers), error.read()
        except TimeoutError as error:
            raise ModelGatewayError(
                "LLM_TIMEOUT",
                f"Model provider timed out: {error}",
            ) from None
        except (urllib.error.URLError, OSError) as error:
            reason = getattr(error, "reason", None)
            if isinstance(reason, TimeoutError):
                raise ModelGatewayError(
                    "LLM_TIMEOUT",
                    f"Model provider timed out: {error}",
                ) from None
            raise ModelGatewayError(
                "INTEGRATION_UNAVAILABLE",
                f"Model provider unreachable: {error}",
            ) from None


def _lower_headers(headers: Any) -> dict[str, str]:
    if headers is None:
        return {}
    return {str(key).lower(): str(value) for key, value in headers.items()}


def _format_messages(request: ModelRequest, prompt_cache: bool) -> list[dict[str, Any]]:
    prefix = 0
    if prompt_cache:
        hint = request.metadata.get("cachePrefixMessages")
        if isinstance(hint, int) and not isinstance(hint, bool) and hint > 0:
            prefix = min(hint, len(request.messages))
    formatted: list[dict[str, Any]] = []
    for index, message in enumerate(request.messages):
        content: Any = message.content
        if index < prefix:
            content = [
                {
                    "type": "text",
                    "text": message.content,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        formatted.append({"role": message.role, "content": content})
    return formatted


_RESPONSE_PARSE_ERRORS = (
    UnicodeDecodeError,
    json.JSONDecodeError,
    KeyError,
    IndexError,
    TypeError,
    ValueError,
)


def _parse_completion_response(
    raw: bytes, model: str, metadata: Mapping[str, Any], in_chars: int
) -> ModelResponse:
    try:
        data = json.loads(raw.decode("utf-8"))
        choice = data["choices"][0]
        content = choice["message"]["content"]
        if not isinstance(content, str):
            raise TypeError("content is not a string")
        usage = data.get("usage") or {}
        return ModelResponse(
            content=content,
            model=str(data.get("model") or model),
            usage=ModelUsage(
                prompt_tokens=int(usage.get("prompt_tokens", 0)),
                completion_tokens=int(usage.get("completion_tokens", 0)),
            ),
            finish_reason=str(choice.get("finish_reason") or "stop"),
        )
    except _RESPONSE_PARSE_ERRORS as error:
        info = AttemptLog(1, 0.0, in_chars, len(raw), "parse_error")
        log_llm_attempt(metadata, info)
        raise ModelGatewayError(
            "LLM_INVALID_RESPONSE",
            f"Model provider returned an unexpected response: {error}",
        ) from None


def _record_post_error(
    ctx: tuple[Mapping[str, Any], int, int],
    started: float,
    req_info: Mapping[str, Any],
    error: ModelGatewayError,
) -> None:
    metadata, attempt_num, in_chars = ctx
    dur = time.monotonic() - started
    outcome = "timeout" if error.code == "LLM_TIMEOUT" else error.code.lower()
    log_llm_attempt(metadata, AttemptLog(attempt_num, dur, in_chars, 0, outcome))
    write_llm_trace(metadata, attempt_num, req_info, {"duration_s": dur, "error": error.code})


def _record_post_ok(
    ctx: tuple[Mapping[str, Any], int, int],
    started: float,
    req_info: Mapping[str, Any],
    result: tuple[int, bytes],
) -> None:
    metadata, attempt_num, in_chars = ctx
    status, raw = result
    dur = time.monotonic() - started
    outcome = "ok" if status < 400 else f"HTTP {status}"
    log_llm_attempt(metadata, AttemptLog(attempt_num, dur, in_chars, len(raw), outcome))
    resp_info = {"duration_s": dur, "status": status, "raw_text": raw.decode("utf-8", "replace")}
    write_llm_trace(metadata, attempt_num, req_info, resp_info)


class OpenAICompatibleGateway:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        transport: HttpTransport | None = None,
        timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[float, float], float] = random.uniform,
        prompt_cache: bool = False,
    ) -> None:
        if not base_url.startswith(("https://", "http://")):
            raise ValueError("Base URL must be an http(s) URL")
        if not model.strip():
            raise ValueError("Model must not be empty")
        if not api_key:
            raise ValueError("API key must not be empty")
        if timeout_seconds <= 0 or max_retries < 0:
            raise ValueError("Timeout must be positive and retries non-negative")
        self._base = base_url.rstrip("/")
        self._model = model.strip()
        self._api_key = api_key
        self._transport = transport or UrlLibTransport()
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._sleep = sleep
        self._rand = rand
        # Prompt caching is opt-in per deployment: only endpoints
        # that understand Anthropic-style cache_control content
        # parts may receive them (the assembly enables this for
        # Anthropic-compatible base URLs). Everywhere else the
        # agents' cachePrefixMessages hint is ignored, as designed.
        self._prompt_cache = prompt_cache

    def _build_payload(self, request: ModelRequest, model: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": _format_messages(request, self._prompt_cache),
        }
        temperature = request.parameters.get("temperature")
        if isinstance(temperature, (int, float)) and not isinstance(temperature, bool):
            payload["temperature"] = temperature
        max_tokens = request.parameters.get("max_tokens")
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            max_tokens = DEFAULT_MAX_TOKENS
        payload["max_tokens"] = max_tokens
        user = conversation_key(request.metadata)
        if user is not None:
            payload["user"] = user
        return payload

    def complete(self, request: ModelRequest) -> ModelResponse:
        model = request.model or self._model
        payload = self._build_payload(request, model)
        in_chars = sum(len(m.content) for m in request.messages)
        timeout_sec = effective_timeout(self._timeout, request)
        status, _headers, raw = self._post_with_retries(
            payload, timeout_seconds=timeout_sec, metadata=request.metadata, in_chars=in_chars
        )
        if status >= 400:
            _raise_provider_error(status, raw)
        return _parse_completion_response(raw, model, request.metadata, in_chars)

    def _single_post(
        self,
        payload: dict[str, Any],
        body: bytes,
        timeout_seconds: float,
        ctx: tuple[Mapping[str, Any], int, int],
    ) -> tuple[int, Mapping[str, str], bytes]:
        url = f"{self._base}/chat/completions"
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        req_info = {"url": url, "headers": headers, "payload": payload}
        started = time.monotonic()
        try:
            status, resp_headers, raw = self._transport.post(
                url, headers=headers, body=body, timeout_seconds=timeout_seconds
            )
        except ModelGatewayError as error:
            _record_post_error(ctx, started, req_info, error)
            raise
        _record_post_ok(ctx, started, req_info, (status, raw))
        return status, resp_headers, raw

    def _post_with_retries(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float,
        metadata: Mapping[str, Any] | None = None,
        in_chars: int = 0,
    ) -> tuple[int, Mapping[str, str], bytes]:
        """POST, retrying transient failures with shared backoff."""
        body = json.dumps(payload).encode("utf-8")
        meta = metadata or {}
        retries = 0
        while True:
            try:
                status, headers, raw = self._single_post(
                    payload, body, timeout_seconds, (meta, retries + 1, in_chars)
                )
            except ModelGatewayError as error:
                if not error.retryable or retries >= self._max_retries:
                    raise
                delay = backoff_delay(retries, retry_after=None, rand=self._rand)
                log_llm_retry(meta, retries + 1, error.code, delay)
                self._sleep(delay)
                retries += 1
                continue
            if (status == 429 or status >= 500) and retries < self._max_retries:
                delay = backoff_delay(
                    retries, retry_after=parse_retry_after(headers), rand=self._rand
                )
                log_llm_retry(meta, retries + 1, f"HTTP {status}", delay)
                self._sleep(delay)
                retries += 1
                continue
            return status, headers, raw


def _provider_error(body: bytes) -> tuple[str, str]:
    """(message, code) from a provider error body; ("", "") if opaque."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "", ""
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            code = error.get("code")
            return (
                message if isinstance(message, str) else "",
                code if isinstance(code, str) else "",
            )
        if isinstance(data.get("message"), str):
            return data["message"], ""
    return "", ""


def _raise_provider_error(status: int, raw: bytes) -> NoReturn:
    """Raise the classified gateway error for a failed response.

    The provider's parsed code and message ride in the details
    (providerCode / providerMessage, the message redacted and
    capped): friendlier rewrites higher up replace the message
    text, and without the details the provider's own diagnosis
    would survive only in a log line. The raised message keeps
    the provider text after the status, redacted the same way.
    Classification still reads the unredacted text.
    """
    detail, provider_code = _provider_error(raw)
    safe = redact_text(detail)
    details: dict[str, Any] = {"httpStatus": status}
    if provider_code:
        details["providerCode"] = redact_text(provider_code)
    if safe:
        details["providerMessage"] = safe[:_PROVIDER_MESSAGE_MAX]
    raise ModelGatewayError(
        _error_code(status, provider_code, detail, raw),
        f"Model provider error (HTTP {status})" + (f": {safe}" if safe else ""),
        details=details,
    )


def _error_code(status: int, provider_code: str, detail: str, raw: bytes) -> str:
    """The gateway error code for a failed provider response.

    The raw body joins the model-marker scan: when the body is not
    the provider's usual JSON envelope the parsed code/message come
    back empty, while the wording that names the model id is still
    in the payload.
    """
    return http_error_code(
        status,
        context_too_long=is_context_too_long(provider_code, detail),
        model_not_supported=is_model_not_supported(
            provider_code,
            detail,
            raw.decode("utf-8", "replace"),
        ),
    )
