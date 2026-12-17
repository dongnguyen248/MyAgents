"""Shared constants, exceptions, protocols, and formatting helpers for ``asf.api.service``.

Dependency-light leaf module: must not import sibling ``asf.api.service``
submodules so package initialization remains acyclic.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any, Protocol

from asf.contracts.models import ActivityEvent

logger = logging.getLogger("asf.api.service")


class MetricsProtocol(Protocol):
    """The fixed evaluation interface the service programs against.

    Implementations are supplied by the assembly (``asf.evaluation`` or a
    test fake); this module deliberately does not import that package.
    """

    def agent_metrics(self, agent_id: str) -> dict[str, Any]: ...

    def overview(self) -> dict[str, Any]: ...

    def events(self) -> list[ActivityEvent]: ...

    def project_outcomes(self, project_id: str) -> dict[str, Any]: ...


class ProjectExistsError(Exception):
    """Raised when creating a project whose id is already registered."""


class ProjectNotFoundError(Exception):
    """Raised when updating or deleting an unknown project id."""


class ProjectConflictError(Exception):
    """Raised when a project cannot change state, e.g. delete with active runs."""


_PROJECT_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*")

# Automatic model routing: a run whose requirement exceeds this many
# characters is classified "complex" at start (context key modelTier)
# and every agent call is upgraded to the shared configured model —
# long requirements produce long specs/plans/code, which are exactly
# what the economy per-agent models truncate or mis-format. Below the
# threshold, runs route per agent as configured and stay cheap.
COMPLEX_REQUIREMENT_CHARS = 6000

# Automatic task splitting: a requirement beyond this size is first
# decomposed into sub-tasks (child runs under the original task id,
# executed one at a time in order) when a decomposer is configured.
# A decomposition failure never blocks the task: it runs whole and
# the failure is recorded on the run (context key splitError,
# exposed in the workflow view).
SPLIT_REQUIREMENT_CHARS = 12_000

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

_AGENT_STATUS_MAP = {
    "RUNNING": "BUSY",
    "IDLE": "IDLE",
    "WAITING": "WAITING",
    "ERROR": "ERROR",
    "DISABLED": "DISABLED",
    "OFFLINE": "OFFLINE",
}

_RESULT_STATUS_MAP = {
    "SUCCESS": "Completed",
    "FAILED": "Failed",
    "REJECTED": "Failed",
    "CANCELLED": "Cancelled",
    "BLOCKED": "Blocked",
    "WAITING": "Running",
}

_TASK_STATUSES = {
    "NEW",
    "QUEUED",
    "SPEC_DRAFT",
    "SPEC_REVIEW",
    "SPEC_REJECTED",
    "SPEC_APPROVED",
    "PLAN_DRAFT",
    "PLAN_REVIEW",
    "PLAN_REJECTED",
    "PLAN_APPROVED",
    "TASK_DRAFT",
    "TASK_REVIEW",
    "TASK_REJECTED",
    "TASK_APPROVED",
    "IMPLEMENTING",
    "CODE_REVIEW",
    "TESTING",
    "CI",
    "READY_TO_MERGE",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
    "BLOCKED",
}

_WORKFLOW_TYPES = {"feature-development", "bug-fix", "refactoring"}
_PRIORITIES = {"LOW", "MEDIUM", "HIGH", "CRITICAL"}
_APPROVAL_TYPES = {"SPEC", "PLAN", "TASK", "CODE_REVIEW", "DEPLOYMENT"}
_TERMINAL_STAGES = {"COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED", "CANCELLED", "BLOCKED"}

_DASHBOARD_STEP_IDS = {
    "spec",
    "plan",
    "task",
    "implementation",
    "code_review",
    "testing",
    "ci",
    "merge",
}
_STEP_ID_BY_STEP_ID = {
    "spec": "spec",
    "plan": "plan",
    "task": "task",
    "implement": "implementation",
    "review": "code_review",
    "test": "testing",
    "ci": "ci",
    "merge": "merge",
}
_STEP_ID_BY_STAGE = {
    "SPEC": "spec",
    "PLAN": "plan",
    "TASK": "task",
    "IMPLEMENTING": "implementation",
    "CODE_REVIEW": "code_review",
    "TESTING": "testing",
    "CI": "ci",
    "READY_TO_MERGE": "merge",
}
_APPROVAL_STEP_IDS = {"spec": "spec_approval", "plan": "plan_approval", "task": "task_approval"}

_ZERO_AGENT_METRICS: dict[str, Any] = {
    "total": 0,
    "completed": 0,
    "running": 0,
    "failed": 0,
    "cancelled": 0,
    "successRate": 0.0,
    "avgDurationSec": 0.0,
    "avgRevisions": 0.0,
    "humanApprovalRate": None,
    "testPassRate": 0.0,
    "ciPassRate": 0.0,
}

_EMPTY_OVERVIEW: dict[str, Any] = {
    "daily": [],
    "human": {
        "approvalRate": 0.0,
        "rejectionRate": 0.0,
        "avgRevisions": 0.0,
        "avgApprovalMinutes": 0.0,
        "daily": [],
    },
    "quality": {
        "codeReviewRejectionRate": 0.0,
        "testPassRate": 0.0,
        "ciPassRate": 0.0,
        "reworkRate": 0.0,
        "daily": [],
    },
    "agents": [],
}

# Dashboard decision kind -> (engine decision, dashboard approval status)
_DECISIONS = {
    "APPROVE": ("APPROVED", "APPROVED"),
    "REJECT": ("REJECTED", "REJECTED"),
    "REQUEST_CHANGES": ("REQUEST_CHANGES", "CHANGES_REQUESTED"),
}


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _parse_iso(value: Any) -> datetime | None:
    """Parses an ISO-8601 timestamp (accepting a trailing 'Z')."""
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _camelize(key: str) -> str:
    head, _, rest = key.partition("_")
    while rest:
        nxt, _, rest = rest.partition("_")
        head += nxt[:1].upper() + nxt[1:]
    return head
