"""LLM defaults, timeouts, retries, and provider endpoint URLs."""

from __future__ import annotations

import os
from typing import Final


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        parsed = int(raw)
    except ValueError:
        return default
    return parsed if parsed > 0 else default


# Default max_tokens sent to OpenAI-compatible chat endpoints (tokens, output)
DEFAULT_MAX_OUTPUT_TOKENS: Final[int] = _int_env("ASF_DEFAULT_MAX_TOKENS", 16_384)

# Default OpenAI-compatible gateway request timeout (seconds, request)
DEFAULT_LLM_TIMEOUT_SECONDS: Final[float] = 300.0

# Default Gemini gateway request timeout (seconds, request)
DEFAULT_GEMINI_TIMEOUT_SECONDS: Final[float] = 120.0

# Default retry count for transient LLM HTTP errors (count, request)
DEFAULT_LLM_MAX_RETRIES: Final[int] = 2

# Minimum per-agent connection timeout allowed in settings (seconds, config)
MIN_LLM_TIMEOUT_SECONDS: Final[int] = 1

# Maximum per-agent connection timeout allowed in settings (seconds, config)
MAX_LLM_TIMEOUT_SECONDS: Final[int] = 3_600

# Minimum recommended timeout for conversational profiles (seconds, config)
MIN_CONVERSATIONAL_TIMEOUT_SECONDS: Final[int] = 120

# Maximum exponential backoff delay between retries (seconds, retry)
MAX_BACKOFF_SECONDS: Final[float] = 60.0

# Default OpenAI API base URL (URL, endpoint)
DEFAULT_OPENAI_BASE_URL: Final[str] = "https://api.openai.com/v1"

# Default GitHub Models inference API base URL (URL, endpoint)
DEFAULT_GITHUB_MODELS_BASE_URL: Final[str] = "https://models.github.ai/inference"

# Default Meta API base URL (URL, endpoint)
DEFAULT_META_BASE_URL: Final[str] = "https://api.meta.ai/v1"

# Default Gemini API base URL (URL, endpoint)
DEFAULT_GEMINI_BASE_URL: Final[str] = "https://generativelanguage.googleapis.com/v1beta"

# Default GitHub REST API base URL (URL, endpoint)
DEFAULT_GITHUB_API_BASE_URL: Final[str] = "https://api.github.com"
