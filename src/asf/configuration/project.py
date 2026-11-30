from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import Field, field_validator

from asf.configuration.platform import ConfigModel

#: How a project's local folder (``repository.path``) is used by runs:
#: ``direct`` — agents edit the folder itself, protected by the undo
#: journal; ``worktree`` — each run gets its own git worktree (a non-git
#: folder falls back to direct with a warning); ``auto`` — worktree for
#: git folders, direct for the rest (the historical behaviour).
WORKSPACE_MODES = ("direct", "worktree", "auto")

#: Profiles that do not declare ``repository.workspaceMode`` keep the
#: historical behaviour; the key only steers local-folder use and has
#: no effect without ``repository.path``.
DEFAULT_WORKSPACE_MODE = "auto"

#: The mode a project created through the dashboard gets when its
#: profile payload does not declare one.
NEW_PROJECT_WORKSPACE_MODE = "direct"

#: Default number of days to retain completed/failed run worktrees and branches.
DEFAULT_BRANCH_RETENTION_DAYS = 7


def branch_retention_days_of(repository: Mapping[str, Any]) -> int:
    """Validated ``repository.branchRetentionDays`` (default 7 days)."""
    raw = repository.get("branchRetentionDays", DEFAULT_BRANCH_RETENTION_DAYS)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ValueError(
            f"repository.branchRetentionDays must be a positive integer; got {raw!r}",
        )
    return raw


def workspace_mode_of(repository: Mapping[str, Any]) -> str:
    """The validated ``repository.workspaceMode`` of a profile."""
    raw = repository.get("workspaceMode", DEFAULT_WORKSPACE_MODE)
    if raw not in WORKSPACE_MODES:
        raise ValueError(
            f"repository.workspaceMode must be one of {', '.join(WORKSPACE_MODES)}; got {raw!r}",
        )
    return str(raw)


def keep_changes_on_failure_of(repository: Mapping[str, Any]) -> bool:
    """The validated ``repository.keepChangesOnFailure`` of a profile.

    Direct mode only: when true, a FAILED or CANCELLED run leaves its
    files in the project folder instead of reverting the undo journal.
    """
    raw = repository.get("keepChangesOnFailure", False)
    if not isinstance(raw, bool):
        raise ValueError(
            f"repository.keepChangesOnFailure must be a boolean; got {raw!r}",
        )
    return raw


class ProjectProfile(ConfigModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = ""
    repository: dict[str, Any]
    technology: dict[str, Any]
    enabled_agents: list[str] = Field(default_factory=list)
    enabled_skills: list[str] = Field(default_factory=list)
    enabled_rules: list[str] = Field(default_factory=list)
    workflow: str = Field(min_length=1)
    configuration: dict[str, Any] = Field(default_factory=dict)
    status: Literal["ACTIVE", "INACTIVE", "ARCHIVED"] = "ACTIVE"

    @field_validator("enabled_rules")
    @classmethod
    def validate_rule_ids(cls, rules: list[str]) -> list[str]:
        if len(set(rules)) != len(rules):
            raise ValueError("enabledRules must not contain duplicates")
        for rule in rules:
            parts = rule.split("/")
            if "\\" in rule or any(part in {"", ".", ".."} for part in parts):
                raise ValueError(f"Invalid rule id: {rule!r}")
            if not rule.lower().endswith(".md"):
                raise ValueError(f"Rule id must name a Markdown file: {rule!r}")
        return rules

    def to_contract(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, mode="json")
