from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, field_validator, model_validator

from asf.common.constants.limits import (
    DEFAULT_CI_TIMEOUT_SECONDS,
    DEFAULT_STATIC_GATE_TIMEOUT_SECONDS,
    MAX_CI_TIMEOUT_SECONDS,
    MAX_STATIC_GATE_TIMEOUT_SECONDS,
    MIN_CI_TIMEOUT_SECONDS,
    MIN_STATIC_GATE_TIMEOUT_SECONDS,
)
from asf.common.constants.workflow import (
    DEFAULT_WORKFLOW_PROFILE,
    DELIVERY_MODES,
    WORKFLOW_PROFILES,
)
from asf.configuration.platform import ConfigModel

if TYPE_CHECKING:
    from asf.agents._shared.syntax_check import SyntaxGateConfig
    from asf.orchestrator.static_gate import StaticGateConfig

_logger = logging.getLogger(__name__)

_ENV_NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")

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
NEW_PROJECT_WORKSPACE_MODE = "auto"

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


def delivery_mode_of(repository: Mapping[str, Any]) -> str | None:
    """The validated optional ``repository.deliveryMode`` of a profile."""
    raw = repository.get("deliveryMode")
    if raw is None:
        return None
    if raw not in DELIVERY_MODES:
        raise ValueError(
            f"repository.deliveryMode must be one of {', '.join(DELIVERY_MODES)}; got {raw!r}",
        )
    return str(raw)


def default_workflow_profile_of(repository: Mapping[str, Any]) -> str:
    """The validated ``repository.defaultWorkflowProfile`` of a profile."""
    raw = repository.get("defaultWorkflowProfile", DEFAULT_WORKFLOW_PROFILE)
    if raw not in WORKFLOW_PROFILES:
        raise ValueError(
            "repository.defaultWorkflowProfile must be one of "
            f"{', '.join(WORKFLOW_PROFILES)}; got {raw!r}",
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


def required_ci_checks_of(repository: Mapping[str, Any]) -> tuple[str, ...]:
    """Validated ``repository.requiredCiChecks`` (empty means all checks must pass)."""
    raw = repository.get("requiredCiChecks")
    if raw is None:
        return ()
    if not isinstance(raw, list) or any(not isinstance(x, str) or not x.strip() for x in raw):
        raise ValueError("repository.requiredCiChecks must be a list of nonblank strings")
    cleaned = [x.strip() for x in raw]
    if len(set(cleaned)) != len(cleaned):
        raise ValueError("repository.requiredCiChecks must not contain duplicates")
    return tuple(cleaned)


def ci_timeout_seconds_of(repository: Mapping[str, Any]) -> int:
    """Validated ``repository.ciTimeoutSeconds`` (default 900s, bounds 30..7200)."""
    raw = repository.get("ciTimeoutSeconds", DEFAULT_CI_TIMEOUT_SECONDS)
    if (
        isinstance(raw, bool)
        or not isinstance(raw, int)
        or not (MIN_CI_TIMEOUT_SECONDS <= raw <= MAX_CI_TIMEOUT_SECONDS)
    ):
        raise ValueError(
            f"repository.ciTimeoutSeconds must be {MIN_CI_TIMEOUT_SECONDS}.."
            f"{MAX_CI_TIMEOUT_SECONDS}; got {raw!r}"
        )
    return raw


def teams_webhook_env_of(configuration: Mapping[str, Any]) -> str | None:
    """Validated ``configuration.teamsWebhookEnv``; rejects raw webhook URLs in YAML."""
    if "teamsWebhookUrl" in configuration:
        raise ValueError(
            "Store Teams webhook URLs in an environment variable via configuration.teamsWebhookEnv"
        )
    raw = configuration.get("teamsWebhookEnv")
    if raw is None:
        return None
    if not isinstance(raw, str) or _ENV_NAME_RE.fullmatch(raw) is None:
        raise ValueError("configuration.teamsWebhookEnv must be a valid environment variable name")
    return raw


class CiFeedbackSettings(ConfigModel):
    max_ci_fix_attempts: int = Field(default=2, ge=0, le=10)
    max_ci_retriggers: int = Field(default=2, ge=0, le=10)
    protected_paths: list[str] = Field(
        default_factory=lambda: [
            ".github/workflows/**",
            ".gitlab-ci.yml",
            "Jenkinsfile",
            "**/Dockerfile*",
        ]
    )
    auto_fix_pipeline_config: bool = False
    allow_retrigger: bool = False


def _validate_project_ci_config(configuration: dict[str, Any]) -> None:
    raw_ci = configuration.get("ci")
    if raw_ci is None:
        return
    if not isinstance(raw_ci, dict):
        raise ValueError("configuration.ci must be an object")
    CiFeedbackSettings.model_validate(raw_ci)


def _validate_project_test_config(configuration: dict[str, Any]) -> None:
    from asf.agents.test.agent import checked_test_commands, checked_test_step_timeout

    raw_commands = configuration.get("testCommands")
    if raw_commands is not None and raw_commands != []:
        checked_test_commands(raw_commands)
    checked_test_step_timeout(configuration.get("testStepTimeoutSeconds"))


class SyntaxGateSettings(ConfigModel):
    mode: Literal["off", "observe", "enforce"] = "enforce"
    exclude_paths: list[str] = Field(default_factory=list)


def _validate_project_syntax_gate_config(configuration: dict[str, Any]) -> None:
    raw = configuration.get("syntaxGate")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("configuration.syntaxGate must be an object")
    SyntaxGateSettings.model_validate(raw)


def syntax_gate_of(
    configuration: Mapping[str, Any],
    *,
    default_mode: Literal["off", "observe", "enforce"] = "enforce",
) -> SyntaxGateConfig:
    """Extract validated ``SyntaxGateConfig`` from project ``configuration``."""
    from asf.agents._shared.syntax_check import SyntaxGateConfig

    raw = configuration.get("syntaxGate")
    if raw is None:
        return SyntaxGateConfig(mode=default_mode)
    if not isinstance(raw, Mapping):
        raise ValueError("configuration.syntaxGate must be an object")
    settings = SyntaxGateSettings.model_validate(dict(raw))
    return SyntaxGateConfig(mode=settings.mode, exclude_paths=tuple(settings.exclude_paths))


def _is_write_capable_formatter(argv: list[str]) -> bool:
    if not argv:
        return False
    tool = Path(argv[0].replace("\\", "/")).name
    if tool == "ruff" and "format" in argv:
        return "--check" not in argv and "--diff" not in argv
    return tool == "prettier" and "--write" in argv


class StaticCheckSettings(ConfigModel):
    name: str = Field(min_length=1)
    argv: list[str] = Field(min_length=1)
    timeout_seconds: int = Field(default=60, ge=5, le=600)
    file_scoped: bool = True
    violation_exit_codes: list[int] = Field(default_factory=lambda: [1])

    @field_validator("argv")
    @classmethod
    def validate_argv(cls, value: list[str]) -> list[str]:
        from asf.orchestrator.static_gate import validate_static_check_command
        from asf.tools.ports import CommandSpec

        if _is_write_capable_formatter(value):
            _logger.warning("Write-capable static check command configured: %s", value[0])
            return value
        validate_static_check_command(CommandSpec(argv=tuple(value)))
        return value

    @field_validator("violation_exit_codes")
    @classmethod
    def validate_exit_codes(cls, value: list[int]) -> list[int]:
        if not value or 0 in value:
            raise ValueError("violationExitCodes must be non-empty and must not include 0")
        return value


class StaticGateSettings(ConfigModel):
    mode: Literal["off", "observe", "enforce"] = "observe"
    exclude_paths: list[str] = Field(default_factory=list)
    protected_config_paths: list[str] = Field(default_factory=list)
    total_timeout_seconds: int = Field(
        default=DEFAULT_STATIC_GATE_TIMEOUT_SECONDS,
        ge=MIN_STATIC_GATE_TIMEOUT_SECONDS,
        le=MAX_STATIC_GATE_TIMEOUT_SECONDS,
    )

    @field_validator("protected_config_paths")
    @classmethod
    def validate_protected_paths(cls, value: list[str]) -> list[str]:
        for pattern in value:
            if pattern.startswith("!"):
                raise ValueError("protectedConfigPaths is additive and cannot negate defaults")
        return value


def _validate_project_static_gate_config(configuration: dict[str, Any]) -> None:
    raw_gate = configuration.get("staticGate")
    if raw_gate is not None:
        if not isinstance(raw_gate, dict):
            raise ValueError("configuration.staticGate must be an object")
        StaticGateSettings.model_validate(raw_gate)
    raw_checks = configuration.get("staticChecks")
    if raw_checks is not None:
        if not isinstance(raw_checks, list):
            raise ValueError("configuration.staticChecks must be a list")
        for entry in raw_checks:
            if not isinstance(entry, dict):
                raise ValueError("Each staticChecks entry must be an object")
            StaticCheckSettings.model_validate(entry)


def static_gate_of(configuration: Mapping[str, Any]) -> StaticGateConfig:
    """Extract validated ``StaticGateConfig`` from project ``configuration``."""
    from asf.orchestrator.static_gate import StaticCheckSpec, StaticGateConfig
    from asf.tools.ports import CommandSpec

    raw_checks = configuration.get("staticChecks")
    if not raw_checks:
        return StaticGateConfig(mode="off")
    if not isinstance(raw_checks, list):
        raise ValueError("configuration.staticChecks must be a list")
    raw_gate = configuration.get("staticGate")
    gate = (
        StaticGateSettings.model_validate(dict(raw_gate))
        if isinstance(raw_gate, Mapping)
        else StaticGateSettings()
    )
    specs = tuple(
        StaticCheckSpec(
            name=chk.name,
            command=CommandSpec(argv=tuple(chk.argv), timeout_seconds=chk.timeout_seconds),
            violation_exit_codes=tuple(chk.violation_exit_codes),
            file_scoped=chk.file_scoped,
        )
        for chk in (StaticCheckSettings.model_validate(dict(e)) for e in raw_checks)
    )
    return StaticGateConfig(
        mode=gate.mode,
        checks=specs,
        exclude_paths=tuple(gate.exclude_paths),
        protected_config_paths=tuple(gate.protected_config_paths),
        total_timeout_seconds=gate.total_timeout_seconds,
    )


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

    @model_validator(mode="after")
    def validate_integration_settings(self) -> ProjectProfile:
        required_ci_checks_of(self.repository)
        ci_timeout_seconds_of(self.repository)
        teams_webhook_env_of(self.configuration)
        _validate_project_test_config(self.configuration)
        _validate_project_ci_config(self.configuration)
        _validate_project_syntax_gate_config(self.configuration)
        _validate_project_static_gate_config(self.configuration)
        return self

    def to_contract(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, mode="json")
