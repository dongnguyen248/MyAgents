"""Shared off-task reply detection and bounded retry helpers for design agents."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from asf.agents._shared.security import redact_text
from asf.contracts.models import ModelMessage, ModelResponse

__all__ = [
    "build_off_task_retry_messages",
    "has_no_heading",
    "is_off_task_reply",
    "log_off_task",
    "off_task_details",
    "plain_order_messages",
    "sum_response_usage",
]

_logger = logging.getLogger(__name__)
_OFF_TASK_MAX_CHARS = 500
_RAW_EXCERPT_CHARS = 300
_ECHO_CHARS = 1200


def has_no_heading(reply: str, *, prefix: str = "#") -> bool:
    """True when no non-empty line starts with ``prefix``."""
    return not any(line.strip().startswith(prefix) for line in reply.splitlines())


def is_off_task_reply(
    raw: str,
    missing: Sequence[str],
    required: Sequence[str],
) -> bool:
    """Structural off-task detection: missing sections and no markdown heading."""
    _ = required
    return bool(missing) and has_no_heading(raw)


def log_off_task(agent_id: str, attempt: int, raw: str) -> None:
    """Log a WARNING with redacted head excerpt when an agent gets an off-task reply."""
    head = repr(redact_text(raw)[:_RAW_EXCERPT_CHARS])
    _logger.warning(
        "Off-task response (agent=%s attempt=%d chars=%d rawHead=%s)",
        agent_id,
        attempt,
        len(raw),
        head,
    )


def off_task_details(raw: str) -> dict[str, Any]:
    """Build redacted diagnostic details for terminal off-task failures."""
    safe = redact_text(raw)
    return {
        "offTask": True,
        "rawLength": len(raw),
        "rawHead": repr(safe[:_RAW_EXCERPT_CHARS]),
        "rawTail": repr(safe[-_RAW_EXCERPT_CHARS:]),
    }


def _retry_note(missing: Sequence[str], doc_label: str) -> str:
    headings = "\n".join(missing)
    return (
        "Yes — draft it here and now. That was the answer to your question, and "
        "the assignment above is a document to write, not a conversation.\n"
        f"Reply with the {doc_label} only and put each of these headings on its own "
        f"line, exactly as written:\n{headings}\n"
        "Start at the first line with the document title. Never ask questions, "
        "never request clarification, never describe the prompt back."
    )


def build_off_task_retry_messages(
    messages: Sequence[ModelMessage],
    missing: Sequence[str],
    rejected: str,
    doc_label: str = "implementation plan",
) -> list[ModelMessage]:
    """Echo the off-task reply as assistant and instruct the model to write the document."""
    echo = rejected.strip()[:_ECHO_CHARS]
    turns = [ModelMessage(role="user", content=_retry_note(missing, doc_label))]
    if echo:
        turns.insert(0, ModelMessage(role="assistant", content=echo))
    return [*messages, *turns]


def plain_order_messages(
    doc_label: str,
    title_hint: str,
    headings: Sequence[str],
    source_text: str,
) -> list[ModelMessage]:
    """Minimal imperative prompt when the first retry still returned no heading."""
    heading_lines = "\n".join(headings)
    system = (
        f"You write {doc_label}s. Reply with the markdown document only: "
        "no greeting, no question, no commentary."
    )
    user = (
        f"Write the {doc_label} for the input below. Reply with the markdown document only.\n"
        f"First line: {title_hint}\n"
        f"Then these sections, in this order, each heading on its own line:\n{heading_lines}\n"
        f"\nInput:\n{source_text.strip()}"
    )
    return [ModelMessage(role="system", content=system), ModelMessage(role="user", content=user)]


def sum_response_usage(responses: Sequence[ModelResponse]) -> ModelResponse:
    """Return the last response with prompt and completion tokens summed across attempts."""
    prompt = sum(item.usage.prompt_tokens for item in responses)
    completion = sum(item.usage.completion_tokens for item in responses)
    return responses[-1].model_copy(
        update={
            "usage": responses[-1].usage.model_copy(
                update={"prompt_tokens": prompt, "completion_tokens": completion}
            )
        }
    )
