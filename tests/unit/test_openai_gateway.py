"""OpenAI-compatible gateway against a fake transport."""

from __future__ import annotations

import json

import pytest

from asf.contracts.models import ModelMessage, ModelRequest
from asf.integrations.openai_compatible import (
    DEFAULT_MAX_TOKENS,
    OpenAICompatibleGateway,
)
from asf.models.errors import ModelGatewayError


class FakeTransport:
    def __init__(self, status: int, payload: object) -> None:
        self.status = status
        self.payload = payload
        self.calls: list[dict] = []

    def post(self, url, *, headers, body, timeout_seconds):  # noqa: ANN001, ANN202
        self.calls.append(
            {
                "url": url,
                "headers": headers,
                "body": json.loads(body),
            }
        )
        raw = (
            self.payload
            if isinstance(self.payload, bytes)
            else json.dumps(
                self.payload,
            ).encode()
        )
        return self.status, {}, raw


def _request() -> ModelRequest:
    return ModelRequest(
        messages=[
            ModelMessage(role="system", content="You write specs."),
            ModelMessage(role="user", content="A calculator"),
        ]
    )


def _gateway(transport: FakeTransport) -> OpenAICompatibleGateway:
    return OpenAICompatibleGateway(
        base_url="https://models.example.com/v1/",
        model="gpt-x",
        api_key="secret-key",
        transport=transport,
        sleep=lambda _: None,  # retries must not slow the suite down
    )


def test_complete_posts_chat_and_parses_response():
    transport = FakeTransport(
        200,
        {
            "model": "gpt-x-2026",
            "choices": [
                {
                    "message": {"role": "assistant", "content": "# SPEC\n..."},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 12, "completion_tokens": 34},
        },
    )
    response = _gateway(transport).complete(_request())
    assert response.content == "# SPEC\n..."
    assert response.model == "gpt-x-2026"
    assert response.usage.prompt_tokens == 12
    assert response.usage.completion_tokens == 34
    (call,) = transport.calls
    assert call["url"] == "https://models.example.com/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer secret-key"
    assert call["body"]["model"] == "gpt-x"
    assert call["body"]["messages"][1] == {"role": "user", "content": "A calculator"}


def test_request_model_and_temperature_pass_through():
    transport = FakeTransport(
        200,
        {
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        },
    )
    request = ModelRequest(
        messages=[ModelMessage(role="user", content="hi")],
        model="other-model",
        parameters={"temperature": 0.2},
    )
    _gateway(transport).complete(request)
    assert transport.calls[0]["body"]["model"] == "other-model"
    assert transport.calls[0]["body"]["temperature"] == 0.2


def test_max_tokens_defaults_high_and_honours_override():
    # Dong's messenger run: with no cap sent, the Copilot proxy cut a
    # spec off after 2 of 7 template sections. The gateway must always
    # send an explicit, generous cap unless the request overrides it.
    ok = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}

    transport = FakeTransport(200, ok)
    _gateway(transport).complete(_request())
    assert transport.calls[0]["body"]["max_tokens"] == DEFAULT_MAX_TOKENS

    transport = FakeTransport(200, ok)
    request = ModelRequest(
        messages=[ModelMessage(role="user", content="hi")],
        parameters={"max_tokens": 2000},
    )
    _gateway(transport).complete(request)
    assert transport.calls[0]["body"]["max_tokens"] == 2000

    # A malformed override falls back to the default, never to absent.
    transport = FakeTransport(200, ok)
    request = ModelRequest(
        messages=[ModelMessage(role="user", content="hi")],
        parameters={"max_tokens": "lots"},
    )
    _gateway(transport).complete(request)
    assert transport.calls[0]["body"]["max_tokens"] == DEFAULT_MAX_TOKENS


def test_http_errors_map_to_gateway_errors():
    transport = FakeTransport(401, {"error": {"message": "bad key"}})
    with pytest.raises(ModelGatewayError) as caught:
        _gateway(transport).complete(_request())
    assert caught.value.code == "LLM_AUTH_FAILED"
    assert "bad key" in caught.value.message

    transport = FakeTransport(503, {"error": {"message": "down"}})
    with pytest.raises(ModelGatewayError) as caught:
        _gateway(transport).complete(_request())
    assert caught.value.code == "INTEGRATION_UNAVAILABLE"


def test_malformed_response_is_an_invalid_response_error():
    transport = FakeTransport(200, {"unexpected": True})
    with pytest.raises(ModelGatewayError) as caught:
        _gateway(transport).complete(_request())
    assert caught.value.code == "LLM_INVALID_RESPONSE"


def test_constructor_validation():
    with pytest.raises(ValueError):
        OpenAICompatibleGateway(base_url="ftp://x", model="m", api_key="k")
    with pytest.raises(ValueError):
        OpenAICompatibleGateway(base_url="https://x", model=" ", api_key="k")
    with pytest.raises(ValueError):
        OpenAICompatibleGateway(base_url="https://x", model="m", api_key="")


_OK = {
    "choices": [
        {
            "message": {"role": "assistant", "content": "done"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
}


class SequenceTransport:
    """Plays back scripted outcomes: exceptions or (status, payload)."""

    def __init__(self, outcomes: list) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0
        self.timeouts: list[float] = []

    def post(self, url, *, headers, body, timeout_seconds):  # noqa: ANN001, ANN202
        self.calls += 1
        self.timeouts.append(timeout_seconds)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        status, payload = outcome
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return status, {}, raw


def _retry_gateway(transport: SequenceTransport, sleeps: list) -> OpenAICompatibleGateway:
    return OpenAICompatibleGateway(
        base_url="https://models.example.com/v1",
        model="gpt-x",
        api_key="key-1",
        transport=transport,
        sleep=sleeps.append,
        rand=lambda _lo, hi: hi,
    )


def _unreachable() -> ModelGatewayError:
    return ModelGatewayError(
        "INTEGRATION_UNAVAILABLE",
        "Model provider unreachable: timed out",
    )


def test_transport_timeout_is_retried_then_succeeds():
    transport = SequenceTransport([_unreachable(), (200, _OK)])
    sleeps: list[float] = []
    response = _retry_gateway(transport, sleeps).complete(_request())
    assert response.content == "done"
    assert transport.calls == 2
    assert sleeps == [1]  # first backoff is 2**0


def test_http_503_is_retried_then_succeeds():
    transport = SequenceTransport([(503, {"error": {"message": "down"}}), (200, _OK)])
    sleeps: list[float] = []
    response = _retry_gateway(transport, sleeps).complete(_request())
    assert response.content == "done"
    assert transport.calls == 2
    assert sleeps == [1]


def test_retries_exhaust_and_raise_the_last_error():
    transport = SequenceTransport([_unreachable(), _unreachable(), _unreachable()])
    sleeps: list[float] = []
    with pytest.raises(ModelGatewayError) as caught:
        _retry_gateway(transport, sleeps).complete(_request())
    assert caught.value.code == "INTEGRATION_UNAVAILABLE"
    assert transport.calls == 3  # initial attempt + 2 retries
    assert sleeps == [1, 2]


def test_client_error_is_not_retried():
    transport = SequenceTransport([(401, {"error": {"message": "bad key"}})])
    sleeps: list[float] = []
    with pytest.raises(ModelGatewayError) as caught:
        _retry_gateway(transport, sleeps).complete(_request())
    assert caught.value.code == "LLM_AUTH_FAILED"
    assert transport.calls == 1
    assert sleeps == []


def test_default_timeout_is_five_minutes():
    transport = SequenceTransport([(200, _OK)])
    _retry_gateway(transport, []).complete(_request())
    assert transport.timeouts == [300.0]


def test_agent_step_is_sent_as_the_conversation_key():
    ok = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
    transport = FakeTransport(200, ok)
    request = _request().model_copy(
        update={"metadata": {"agentId": "agent-spec", "requestId": "req-1"}}
    )

    _gateway(transport).complete(request)

    # muse2api continues a thread only for a non-empty ``user``; without
    # it the repair turn re-sends the whole prompt as a new question.
    assert transport.calls[0]["body"]["user"] == "agent-spec:req-1"


def test_no_conversation_key_without_an_agent_step():
    ok = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
    transport = FakeTransport(200, ok)

    _gateway(transport).complete(_request())

    assert "user" not in transport.calls[0]["body"]


class _SequenceTransport:
    def __init__(self, *items: object) -> None:
        self._items = list(items)

    def post(self, url, *, headers, body, timeout_seconds):  # noqa: ANN001, ANN202
        item = self._items.pop(0)
        if isinstance(item, Exception):
            raise item
        status, payload = item  # type: ignore[misc]
        return status, {}, json.dumps(payload).encode()


def test_gateway_logs_attempts_and_retries_without_leaking_secrets(caplog):
    import logging

    err = ModelGatewayError("LLM_TIMEOUT", "timed out")
    ok = {"choices": [{"message": {"content": "SECRET_REPLY_BODY"}, "finish_reason": "stop"}]}
    transport = _SequenceTransport(err, (200, ok))
    gw = OpenAICompatibleGateway(
        base_url="https://api.example.com/v1",
        model="gpt-4o",
        api_key="sk-secret-key-xyz",
        transport=transport,
        max_retries=1,
        sleep=lambda _s: None,
        rand=lambda _a, _b: 0.5,
    )
    req = ModelRequest(
        messages=[ModelMessage(role="user", content="SECRET_PROMPT_BODY")],
        metadata={"agentId": "agent-spec", "requestId": "req-log-1"},
    )
    with caplog.at_level(logging.INFO, logger="asf.integrations.llm"):
        res = gw.complete(req)
    assert res.content == "SECRET_REPLY_BODY"
    logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "agent=agent-spec" in logs
    assert "requestId=req-log-1" in logs
    assert "attempt=1" in logs and "outcome=timeout" in logs
    assert "LLM retry:" in logs and "reason=LLM_TIMEOUT" in logs and "backoff=" in logs
    assert "attempt=2" in logs and "outcome=ok" in logs
    assert "SECRET_PROMPT_BODY" not in logs
    assert "SECRET_REPLY_BODY" not in logs
    assert "sk-secret-key-xyz" not in logs


def test_gateway_trace_dir_disabled_by_default_and_masks_key_when_enabled(tmp_path, monkeypatch):
    ok = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
    transport = FakeTransport(200, ok)
    req = ModelRequest(
        messages=[ModelMessage(role="user", content="hi")],
        metadata={"agentId": "agent-spec", "requestId": "req-trace-1"},
    )
    monkeypatch.delenv("ASF_LLM_TRACE_DIR", raising=False)
    _gateway(transport).complete(req)
    assert list(tmp_path.iterdir()) == []

    monkeypatch.setenv("ASF_LLM_TRACE_DIR", str(tmp_path))
    gw = OpenAICompatibleGateway(
        base_url="https://api.example.com/v1",
        model="gpt-4o",
        api_key="sk-secret-trace-999",
        transport=transport,
    )
    gw.complete(req)
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1
    raw_trace = files[0].read_text(encoding="utf-8")
    assert "sk-secret-trace-999" not in raw_trace
    assert "Bearer ***" in raw_trace
