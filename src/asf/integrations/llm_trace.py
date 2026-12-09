"""Attempt-level LLM gateway logging and opt-in trace capture."""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asf.agents._shared.security import redact_text

logger = logging.getLogger("asf.integrations.llm")

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_SENSITIVE_HEADER_TOKENS = ("authorization", "key", "token", "secret")


def _mask_headers(headers: Mapping[str, str]) -> dict[str, str]:
    masked: dict[str, str] = {}
    for key, val in headers.items():
        lowered = key.lower()
        if any(tok in lowered for tok in _SENSITIVE_HEADER_TOKENS):
            masked[key] = "Bearer ***" if lowered == "authorization" else "***"
        else:
            masked[key] = val
    return masked


@dataclass(frozen=True)
class AttemptLog:
    attempt: int
    duration_s: float
    in_chars: int
    out_chars: int
    outcome: str


def log_llm_attempt(metadata: Mapping[str, Any], info: AttemptLog) -> None:
    """Log one gateway attempt without leaking prompt/response bodies or keys."""
    agent_id = str(metadata.get("agentId") or "unknown")
    request_id = str(metadata.get("requestId") or "unknown")
    logger.info(
        "LLM attempt: agent=%s requestId=%s attempt=%d duration=%.3fs "
        "inChars=%d outChars=%d outcome=%s",
        agent_id,
        request_id,
        info.attempt,
        info.duration_s,
        info.in_chars,
        info.out_chars,
        info.outcome,
    )


def log_llm_retry(
    metadata: Mapping[str, Any],
    attempt: int,
    reason: str,
    backoff_s: float,
) -> None:
    """Log a warning before sleeping for a gateway retry."""
    agent_id = str(metadata.get("agentId") or "unknown")
    request_id = str(metadata.get("requestId") or "unknown")
    logger.warning(
        "LLM retry: agent=%s requestId=%s attempt=%d reason=%s backoff=%.2fs",
        agent_id,
        request_id,
        attempt,
        reason,
        backoff_s,
    )


def write_llm_trace(
    metadata: Mapping[str, Any],
    attempt: int,
    request_info: Mapping[str, Any],
    response_info: Mapping[str, Any],
) -> None:
    """Write masked request/response trace JSON when ASF_LLM_TRACE_DIR is set."""
    trace_dir = os.environ.get("ASF_LLM_TRACE_DIR", "").strip()
    if not trace_dir:
        return
    req_id = _SAFE_NAME_RE.sub("_", str(metadata.get("requestId") or "unknown"))
    agent_id = _SAFE_NAME_RE.sub("_", str(metadata.get("agentId") or "unknown"))
    out_dir = Path(trace_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "agentId": str(metadata.get("agentId") or "unknown"),
        "requestId": str(metadata.get("requestId") or "unknown"),
        "attempt": attempt,
        "url": request_info.get("url"),
        "headers": _mask_headers(request_info.get("headers") or {}),
        "requestBody": request_info.get("payload"),
        "durationSeconds": response_info.get("duration_s"),
        "httpStatus": response_info.get("status"),
        "responseBody": redact_text(str(response_info.get("raw_text") or "")),
        "error": response_info.get("error"),
    }
    target = out_dir / f"{agent_id}_{req_id}_attempt{attempt}.json"
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
