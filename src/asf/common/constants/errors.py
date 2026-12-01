"""Canonical platform and integration error codes."""

from __future__ import annotations

from typing import Final

# Request or artifact validation failed (code, error)
ERR_VALIDATION_FAILED: Final[str] = "VALIDATION_FAILED"

# LLM output failed format or structural validation (code, error)
ERR_LLM_INVALID_RESPONSE: Final[str] = "LLM_INVALID_RESPONSE"

# LLM gateway request timed out (code, error)
ERR_LLM_TIMEOUT: Final[str] = "LLM_TIMEOUT"

# LLM response was cut off at max_tokens (code, error)
ERR_LLM_OUTPUT_TRUNCATED: Final[str] = "LLM_OUTPUT_TRUNCATED"

# External integration or sandbox unavailable (code, error)
ERR_INTEGRATION_UNAVAILABLE: Final[str] = "INTEGRATION_UNAVAILABLE"

# Git hosting provider API or git push failure (code, error)
ERR_HOSTING_ERROR: Final[str] = "HOSTING_ERROR"
