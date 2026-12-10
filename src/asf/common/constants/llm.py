"""LLM defaults, timeouts, retries, and provider endpoint URLs."""

from __future__ import annotations

import logging
import os
from typing import Final

logger = logging.getLogger(__name__)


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

# Minimum per-agent maxRetries allowed in settings (count, config)
MIN_LLM_MAX_RETRIES: Final[int] = 0

# Maximum per-agent maxRetries allowed in settings (count, config)
MAX_LLM_MAX_RETRIES: Final[int] = 5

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

# Default POSCO P-GPT API base URL (URL, endpoint)
DEFAULT_POSCO_PGPT_BASE_URL: Final[str] = "http://aigpt.posco.net/gpgpta01-gpt"

# Default POSCO EP Lite login URLs (URL, auth)
DEFAULT_POSCO_LOGIN_URL: Final[str] = "https://one.posco.net/"
DEFAULT_POSCO_LOGIN_PROC_URL: Final[str] = (
    "https://one.posco.net/idms/webapps/jsp/one/login/login_proc.jsp"
)
DEFAULT_POSCO_PGPT_SSO_URL: Final[str] = (
    "https://one.posco.net/idms/webapps/jsp/one/one_redirect.jsp"
    "?redir_url=http://aigpt.posco.net/gpgpta01-gpt/service/loginV2"
)

# Default POSCO P-GPT room id and request timeout (id, seconds)
DEFAULT_POSCO_PGPT_ROOM_ID: Final[str] = "5020105"
DEFAULT_POSCO_PGPT_TIMEOUT_SECONDS: Final[float] = 120.0

# Default context window assumed for unknown models (tokens, input+output)
DEFAULT_CONTEXT_WINDOW_TOKENS: Final[int] = _int_env("ASF_DEFAULT_CONTEXT_WINDOW_TOKENS", 128_000)

# Conservative character-to-token ratio for budget estimation (chars/token, input)
CHARS_PER_TOKEN_ESTIMATE: Final[int] = _int_env("ASF_CHARS_PER_TOKEN_ESTIMATE", 4)

# Tokens reserved for system prompt, rules, and formatting overhead (tokens, input)
PROMPT_OVERHEAD_RESERVED_TOKENS: Final[int] = _int_env("ASF_PROMPT_OVERHEAD_RESERVED_TOKENS", 4_096)

# Known model context windows keyed by model-id prefix (tokens, input+output)
MODEL_CONTEXT_WINDOWS: Final[dict[str, int]] = {
    "gpt-3.5-turbo": 16_385,
    "gpt-4-0613": 8_192,
    "gpt-4": 8_192,
    "gpt-4-turbo": 128_000,
    "gpt-4o": 128_000,
    "gpt-4.1": 1_047_576,
    "gpt-5": 200_000,
    "gpt-6": 200_000,
    "claude-haiku-4.5": 200_000,
    "claude-sonnet-4": 200_000,
    "claude-sonnet-5.5": 200_000,
    "claude-": 200_000,
    "gemini-": 1_000_000,
    "deepseek-": 128_000,
    "grok-": 128_000,
    "muse-": 128_000,
}

_WARNED_UNKNOWN_MODELS: set[str] = set()


def context_window_for(model: str | None) -> int:
    """Return context window tokens via longest prefix match, or default with once-warning."""
    normalized = (model or "").strip().lower()
    if not normalized:
        return DEFAULT_CONTEXT_WINDOW_TOKENS
    for prefix in sorted(MODEL_CONTEXT_WINDOWS, key=len, reverse=True):
        if normalized.startswith(prefix):
            return MODEL_CONTEXT_WINDOWS[prefix]
    if normalized not in _WARNED_UNKNOWN_MODELS:
        _WARNED_UNKNOWN_MODELS.add(normalized)
        logger.warning(
            "Unknown model %r for context window lookup; using default %d tokens",
            model,
            DEFAULT_CONTEXT_WINDOW_TOKENS,
        )
    return DEFAULT_CONTEXT_WINDOW_TOKENS


def compute_input_budget_chars(
    model: str | None,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
) -> int:
    """Pure char input budget: (context_window - max_output - overhead) * chars_per_token."""
    window = context_window_for(model)
    remaining_tokens = window - max_output_tokens - PROMPT_OVERHEAD_RESERVED_TOKENS
    if remaining_tokens <= 0:
        raise ValueError(
            f"Invalid token budget for model {model or 'default'!r}: "
            f"context_window={window}, max_output_tokens={max_output_tokens}, "
            f"overhead={PROMPT_OVERHEAD_RESERVED_TOKENS} leaves {remaining_tokens} tokens",
        )
    return remaining_tokens * CHARS_PER_TOKEN_ESTIMATE


def effective_input_limit_chars(
    hard_cap_chars: int,
    model: str | None,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
) -> int:
    """Return min(hard_cap_chars, compute_input_budget_chars(model, max_output_tokens))."""
    return min(hard_cap_chars, compute_input_budget_chars(model, max_output_tokens))
