"""Conversational prompt formatting for text-only chat-UI proxies."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from asf.common.constants.llm import MIN_CONVERSATIONAL_TIMEOUT_SECONDS
from asf.contracts.models import ModelMessage, ModelRequest, ModelResponse
from asf.models.ports import ModelGateway

PROMPT_STYLES = ("standard", "conversational")
DEFAULT_PROMPT_STYLE = "standard"
TOOL_CALLING_AGENTS = frozenset({"implement", "test", "fix"})

_STRIP_BLOCKS = (
    re.compile(r"\[PROJECT RULES\].*?\[/PROJECT RULES\]\s*", re.DOTALL),
    re.compile(r"\[PLATFORM RULES\].*?\[/PLATFORM RULES\]\s*", re.DOTALL),
    re.compile(r"<system_instructions>.*?</system_instructions>\s*", re.DOTALL),
)


def validated_prompt_style(value: Any) -> str:
    """Validate and return a promptStyle value (default ``standard``)."""
    if value is None or value == "":
        return DEFAULT_PROMPT_STYLE
    if not isinstance(value, str) or value not in PROMPT_STYLES:
        raise ValueError(
            f"promptStyle must be one of {', '.join(PROMPT_STYLES)}; got {value!r}",
        )
    return value


def _strip_redundant_blocks(text: str) -> str:
    cleaned = text
    for pattern in _STRIP_BLOCKS:
        cleaned = pattern.sub("", cleaned)
    return cleaned.strip()


def _last_followup_user_message(messages: Sequence[ModelMessage]) -> str | None:
    has_assistant = any(m.role == "assistant" for m in messages)
    if not has_assistant:
        return None
    for msg in reversed(messages):
        if msg.role == "user" and msg.content.strip():
            return msg.content.strip()
    return None


def _joined_role_text(messages: Sequence[ModelMessage], *, want_system: bool) -> str:
    parts = [
        _strip_redundant_blocks(m.content) for m in messages if (m.role == "system") == want_system
    ]
    return "\n\n".join(part for part in parts if part)


def format_conversational_messages(messages: Sequence[ModelMessage]) -> list[dict[str, str]]:
    """Package messages as a single first-person user turn or concise follow-up."""
    followup = _last_followup_user_message(messages)
    if followup is not None:
        return [{"role": "user", "content": _strip_redundant_blocks(followup)}]
    sys_text = _joined_role_text(messages, want_system=True)
    usr_text = _joined_role_text(messages, want_system=False)
    if sys_text and usr_text:
        combined = f"I need your help with the following task.\n\n{sys_text}\n\n{usr_text}"
    else:
        combined = sys_text or usr_text
    return [{"role": "user", "content": combined}]


def wrap_prompt_style(gateway: ModelGateway, settings: Mapping[str, Any]) -> ModelGateway:
    """Wrap gateway in ConversationalGateway when promptStyle is conversational."""
    if validated_prompt_style(settings.get("promptStyle")) == "conversational":
        return ConversationalGateway(gateway)
    return gateway


def is_conversational_gateway(gateway: Any) -> bool:
    """True when the gateway (or any wrapped inner gateway) is ConversationalGateway."""
    seen: set[int] = set()
    current = gateway
    while current is not None and id(current) not in seen:
        if isinstance(current, ConversationalGateway):
            return True
        seen.add(id(current))
        current = (
            getattr(current, "_inner", None)
            or getattr(current, "inner", None)
            or getattr(current, "_gateway", None)
            or getattr(current, "_models", None)
        )
    return False


def concise_followup_note(missing: Sequence[str], document_kind: str) -> str:
    """Short follow-up asking only for missing template sections."""
    headings = "\n".join(missing)
    return (
        f"Please update the {document_kind} to include these missing sections:\n"
        f"{headings}\n"
        "Output only the complete markdown document."
    )


def check_tool_calling_prompt_style(agent: str, prompt_style: Any) -> None:
    """Reject conversational promptStyle for agents that require tool calling."""
    if validated_prompt_style(prompt_style) != "conversational":
        return
    normalized = str(agent).strip().lower().removeprefix("agent-")
    if normalized in TOOL_CALLING_AGENTS:
        raise ValueError(
            f"Agent {agent!r} requires tool calling and cannot use "
            "promptStyle='conversational'; assign a standard tool-capable provider.",
        )


def connection_warnings(profile: Mapping[str, Any]) -> list[str]:
    """Non-fatal operator warnings for a connection profile."""
    if validated_prompt_style(profile.get("promptStyle")) != "conversational":
        return []
    timeout = profile.get("timeoutSeconds")
    if (
        isinstance(timeout, (int, float))
        and not isinstance(timeout, bool)
        and timeout < MIN_CONVERSATIONAL_TIMEOUT_SECONDS
    ):
        return [
            f"timeoutSeconds ({timeout}s) is below {MIN_CONVERSATIONAL_TIMEOUT_SECONDS}s "
            "for a conversational profile; 180-300s is recommended.",
        ]
    return []


class ConversationalGateway:
    """Wraps a ModelGateway to emit conversational single-user-turn prompts."""

    is_conversational: bool = True

    def __init__(self, inner: ModelGateway) -> None:
        self._inner = inner

    def complete(self, request: ModelRequest) -> ModelResponse:
        formatted = format_conversational_messages(request.messages)
        wrapped = request.model_copy(
            update={
                "messages": [ModelMessage(role="user", content=m["content"]) for m in formatted]
            }
        )
        return self._inner.complete(wrapped)
