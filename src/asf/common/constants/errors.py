"""Canonical platform and integration error codes."""

from __future__ import annotations

from enum import StrEnum
from typing import Final


class BlockedReason(StrEnum):
    REVIEWER_SCHEMA_EXHAUSTED = "REVIEWER_SCHEMA_EXHAUSTED"
    REVIEW_REVISIONS_EXHAUSTED = "REVIEW_REVISIONS_EXHAUSTED"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    POLICY_DENIED = "POLICY_DENIED"
    DEFINITION_DRIFT = "DEFINITION_DRIFT"
    ENV_FAILURE = "ENV_FAILURE"
    TEST_TIMEOUT = "TEST_TIMEOUT"


# Request or artifact validation failed (code, error)
ERR_VALIDATION_FAILED: Final[str] = "VALIDATION_FAILED"

# Test command failed due to environment or baseline issue (code, error)
ERR_ENV_FAILURE: Final[str] = "ENV_FAILURE"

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

# Working branch push failed (code, error)
ERR_PUSH_WORKING_BRANCH_FAILED: Final[str] = "PUSH_WORKING_BRANCH_FAILED"

# No CI gate / required check found for pushed commit (code, error)
ERR_CI_GATE_MISSING: Final[str] = "CI_GATE_MISSING"

# Remote CI check or pipeline failed (code, error)
ERR_CI_FAILED: Final[str] = "CI_FAILED"

# Remote CI check polling timed out (code, error)
ERR_CI_TIMEOUT: Final[str] = "CI_TIMEOUT"

# Local merge into targetBranch conflicted (code, error)
ERR_MERGE_CONFLICT: Final[str] = "MERGE_CONFLICT"

# Local targetBranch working tree has uncommitted edits (code, error)
ERR_DIRTY_WORKTREE: Final[str] = "DIRTY_WORKTREE"

# Local repository HEAD is not checked out to targetBranch (code, error)
ERR_TARGET_NOT_CHECKED_OUT: Final[str] = "TARGET_NOT_CHECKED_OUT"

# Target branch push to origin failed after local merge (code, error)
ERR_PUSH_TARGET_FAILED: Final[str] = "PUSH_TARGET_FAILED"

# Local/remote branch diverged non-fast-forward (detail reason)
ERR_REMOTE_DIVERGED: Final[str] = "REMOTE_DIVERGED"

# Target branch protected by remote policy (detail reason)
ERR_PROTECTED_BRANCH: Final[str] = "PROTECTED_BRANCH"

# Static gate config file modified in ChangeSet (detail reason)
ERR_STATIC_GATE_CONFIG_TAMPER: Final[str] = "STATIC_GATE_CONFIG_TAMPERED"

# Pre-review static gate exceeded total timeout (detail reason)
ERR_STATIC_GATE_TIMEOUT: Final[str] = "STATIC_GATE_TIMEOUT"

# Direct-push refused because ChangeSet produced no file changes (code, error)
ERR_NO_CHANGES: Final[str] = "NO_CHANGES"

# Sensitive credential material detected before commit/push (code, error)
ERR_SENSITIVE_DATA_DETECTED: Final[str] = "SENSITIVE_DATA_DETECTED"

# Ordered integration step keys tracked on WorkflowExecution
INTEGRATION_STEP_KEYS: Final[tuple[str, ...]] = (
    "test",
    "push_working_branch",
    "ci_gate",
    "merge_target",
    "push_target",
    "teams_report",
)
