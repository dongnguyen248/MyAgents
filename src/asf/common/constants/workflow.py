"""Canonical workflow profiles, delivery modes, and task dispatch priorities."""

from __future__ import annotations

from typing import Final, Literal

WorkflowProfile = Literal["full", "quick", "quick-review"]
DeliveryMode = Literal["pull-request", "merge-target", "direct-push"]
TaskPriority = Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]

WORKFLOW_PROFILE_FULL: Final[WorkflowProfile] = "full"
WORKFLOW_PROFILE_QUICK: Final[WorkflowProfile] = "quick"
WORKFLOW_PROFILE_QUICK_REVIEW: Final[WorkflowProfile] = "quick-review"
WORKFLOW_PROFILES: Final[tuple[WorkflowProfile, ...]] = (
    WORKFLOW_PROFILE_FULL,
    WORKFLOW_PROFILE_QUICK,
    WORKFLOW_PROFILE_QUICK_REVIEW,
)
DEFAULT_WORKFLOW_PROFILE: Final[WorkflowProfile] = WORKFLOW_PROFILE_FULL

DELIVERY_MODE_PULL_REQUEST: Final[DeliveryMode] = "pull-request"
DELIVERY_MODE_MERGE_TARGET: Final[DeliveryMode] = "merge-target"
DELIVERY_MODE_DIRECT_PUSH: Final[DeliveryMode] = "direct-push"
DELIVERY_MODES: Final[tuple[DeliveryMode, ...]] = (
    DELIVERY_MODE_PULL_REQUEST,
    DELIVERY_MODE_MERGE_TARGET,
    DELIVERY_MODE_DIRECT_PUSH,
)

WORKFLOW_ID_FULL: Final[str] = "software-development"
WORKFLOW_ID_QUICK: Final[str] = "quick-fix"
WORKFLOW_ID_QUICK_REVIEW: Final[str] = "quick-review"

WORKFLOW_ID_BY_PROFILE: Final[dict[str, str]] = {
    WORKFLOW_PROFILE_FULL: WORKFLOW_ID_FULL,
    WORKFLOW_PROFILE_QUICK: WORKFLOW_ID_QUICK,
    WORKFLOW_PROFILE_QUICK_REVIEW: WORKFLOW_ID_QUICK_REVIEW,
}

PROFILE_BY_WORKFLOW_ID: Final[dict[str, WorkflowProfile]] = {
    WORKFLOW_ID_FULL: WORKFLOW_PROFILE_FULL,
    WORKFLOW_ID_QUICK: WORKFLOW_PROFILE_QUICK,
    WORKFLOW_ID_QUICK_REVIEW: WORKFLOW_PROFILE_QUICK_REVIEW,
}

WORKFLOW_TYPE_DEFAULT_PROFILE: Final[dict[str, WorkflowProfile]] = {
    "bug-fix": WORKFLOW_PROFILE_QUICK,
    "refactoring": WORKFLOW_PROFILE_QUICK_REVIEW,
    "feature-development": WORKFLOW_PROFILE_FULL,
}

DEFAULT_TASK_PRIORITY: Final[TaskPriority] = "MEDIUM"
PRIORITY_RANK: Final[dict[str, int]] = {
    "CRITICAL": 0,
    "HIGH": 1,
    "MEDIUM": 2,
    "LOW": 3,
}

QUICK_PROFILES: Final[frozenset[str]] = frozenset(
    {WORKFLOW_PROFILE_QUICK, WORKFLOW_PROFILE_QUICK_REVIEW}
)

QUEUE_REASON_WORKSPACE_BUSY: Final[str] = "workspace-busy"

# Thresholds for auto-approving small SPEC artifacts after mechanical checks pass
SMALL_SPEC_MAX_REQUIREMENTS: Final[int] = 8
SMALL_SPEC_MAX_CHARS: Final[int] = 6_000
