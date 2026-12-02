"""Tests for conversational prompt packaging (T001)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.configured_gateway import build_configured_gateway
from asf.contracts.models import ModelMessage, ModelRequest
from asf.integrations.conversational_prompt import (
    DEFAULT_PROMPT_STYLE,
    PROMPT_STYLES,
    ConversationalGateway,
    format_conversational_messages,
)
from asf.integrations.openai_compatible import OpenAICompatibleGateway


class _FakeTransport:
    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
    ) -> tuple[int, Mapping[str, str], bytes]:
        self.payloads.append(json.loads(body.decode("utf-8")))
        resp = {
            "id": "cmp-1",
            "choices": [
                {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }
        return 200, {}, json.dumps(resp).encode("utf-8")


def test_conversational_initial_turn_emits_single_user_message_without_system() -> None:
    msgs = [
        ModelMessage(
            role="system",
            content=(
                "You are a specification writer.\n"
                "[PROJECT RULES]\nFollow all rules.\n[/PROJECT RULES]\n"
                "Write a clear spec."
            ),
        ),
        ModelMessage(
            role="user",
            content=(
                "[PLATFORM RULES]\nAlways check.\n[/PLATFORM RULES]\n"
                "Requirement: Build a login form."
            ),
        ),
    ]
    formatted = format_conversational_messages(msgs)
    assert len(formatted) == 1
    assert formatted[0]["role"] == "user"
    assert "[PROJECT RULES]" not in formatted[0]["content"]
    assert "[PLATFORM RULES]" not in formatted[0]["content"]
    assert "Build a login form." in formatted[0]["content"]


def test_openai_compatible_gateway_respects_prompt_style() -> None:
    assert DEFAULT_PROMPT_STYLE == "standard"
    assert PROMPT_STYLES == ("standard", "conversational")

    req = ModelRequest(
        model="gpt-4o",
        messages=[
            ModelMessage(role="system", content="System rules."),
            ModelMessage(role="user", content="Write a spec."),
        ],
        metadata={"agentId": "agent-spec", "requestId": "req-1"},
    )

    t_std = _FakeTransport()
    gw_std = OpenAICompatibleGateway(
        base_url="https://api.example.com/v1",
        model="gpt-4o",
        api_key="test-key",
        transport=t_std,
    )
    gw_std.complete(req)
    assert [m["role"] for m in t_std.payloads[0]["messages"]] == ["system", "user"]

    t_conv = _FakeTransport()
    gw_conv = ConversationalGateway(
        OpenAICompatibleGateway(
            base_url="https://api.example.com/v1",
            model="gpt-4o",
            api_key="test-key",
            transport=t_conv,
        )
    )
    gw_conv.complete(req)
    assert [m["role"] for m in t_conv.payloads[0]["messages"]] == ["user"]
    assert t_conv.payloads[0]["user"] == "agent-spec:req-1"


def test_build_configured_gateway_forwards_prompt_style() -> None:
    transport = _FakeTransport()
    gw = build_configured_gateway(
        {
            "provider": "custom",
            "baseUrl": "http://localhost:8000/v1",
            "model": "muse",
            "apiKey": "local-key",
            "promptStyle": "conversational",
        },
        transport=transport,
    )
    assert isinstance(gw, ConversationalGateway)
    gw.complete(
        ModelRequest(
            model="muse",
            messages=[
                ModelMessage(role="system", content="System instructions."),
                ModelMessage(role="user", content="Draft plan."),
            ],
        )
    )
    assert [m["role"] for m in transport.payloads[0]["messages"]] == ["user"]
