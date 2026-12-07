"""Runnable dashboard-backend demo assembly.

    .venv/bin/python -m asf.api.demo --port 8000        # serve the REST/SSE API
    .venv/bin/python -m asf.api.demo --selftest         # headless end-to-end run

All eight real agents are registered with one deterministic routing
``ScriptedModelGateway``: replies are chosen per agent from the system
prompt and use the exact canned SPEC/PLAN/TASK/CODE/CODE_REVIEW formats the
agents' own tests use. The TestAgent is deterministic: it runs against a
scripted sandbox, except for projects whose profile sets
``repository.path`` — those get the real local workspace adapters
(``asf.tools.local``), so their change sets land in the project folder
and their configured test commands run there for real. This demonstrates
wiring, not real LLM reasoning.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import os
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml

import asf
from asf import logging_setup
from asf.agents._shared.rules import attach_design_budget
from asf.agents.artifact_review.factory import build_artifact_review_agent
from asf.agents.base import AgentRuntime
from asf.agents.fix.factory import build_fix_agent
from asf.agents.implement.factory import build_implement_agent
from asf.agents.plan.factory import build_plan_agent
from asf.agents.review.factory import build_review_agent
from asf.agents.spec.factory import build_spec_agent
from asf.agents.task.factory import build_task_agent
from asf.agents.test.factory import build_test_agent
from asf.api.agent_rule_settings import AgentRuleSettings
from asf.api.agent_skill_settings import AgentSkillSettings
from asf.api.app import create_app
from asf.api.decomposer import RequirementDecomposer
from asf.api.demo_gateway import DemoRoutingGateway
from asf.api.demo_selftest import run_selftest
from asf.api.hosting_tokens import HostingTokens
from asf.api.llm_profiles import LlmProfiles
from asf.api.map_routes import register_map_routes
from asf.api.model_settings import ModelSettings, SettingsRoutingGateway
from asf.api.project_rule_resolution import project_rules_text
from asf.api.project_skills import resolve_project_skills
from asf.api.retention_loop import start_service_retention_loop
from asf.api.rule_catalogue import resolve_agent_rules, rule_root
from asf.api.service import FactoryService
from asf.api.service.agent_skill_queries import agent_skill_snapshot
from asf.api.service.map_hub import live_map_enabled
from asf.api.service.map_publisher import (
    build_map_hosting_actions,
    build_map_tool_ports,
    install_live_map,
    wrap_live_map_publisher,
)
from asf.approval.mode import DEFAULT_MAX_REVIEW_ROUNDS
from asf.approval.models import ApprovalPolicy
from asf.common.constants.paths import HOSTING_TOKENS_FILENAME, MODEL_SETTINGS_FILENAME
from asf.configuration.loader import load_platform_config, load_projects
from asf.configuration.platform import PlatformConfig
from asf.configuration.project import (
    ProjectProfile,
    keep_changes_on_failure_of,
    workspace_mode_of,
)
from asf.configuration.secrets import SecretRef
from asf.configuration.yamlio import scan_secrets
from asf.contracts.models import (
    ActivityEvent,
    AgentResult,
)
from asf.models.limited import ConcurrencyLimitedGateway
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.budget import RunBudget
from asf.orchestrator.code_loop import CodeLoopPolicy
from asf.orchestrator.integration_wiring import wire_production_integration
from asf.orchestrator.ports import ExecutionStore
from asf.orchestrator.run_lifecycle import record_engine_event
from asf.orchestrator.workflow_catalog import register_workflows
from asf.storage.mariadb import MariaDbConfig, MariaDbExecutionStore
from asf.storage.memory import InMemoryStore
from asf.tools.journal import JournalStore
from asf.tools.local import (
    DirectWorkspace,
    LocalWorkspace,
    ProjectWorkspaceSettings,
    RunWorkspaceOutcome,
    SandboxResourceLimits,
    SandboxSettings,
    resolve_sandbox_python,
)
from asf.tools.ports import RepositoryPort, SandboxPort
from asf.tools.workspace_binding import WorkspaceBindingAgent as _WorkspaceBindingAgent
from asf.tools.worktree import GitWorktreeWorkspace
from asf.workflow.loader import load_workflow, load_workflows

logger = logging.getLogger(__name__)


class _FallbackMetrics:
    """Minimal in-memory metrics recorder used until asf.evaluation lands."""

    def __init__(self) -> None:
        self._results: list[AgentResult] = []
        self._events: list[ActivityEvent] = []
        self._decisions: list[dict[str, Any]] = []

    def record(
        self,
        agent_id: str,
        result: AgentResult,
        *,
        run_id: str | None = None,
    ) -> None:
        self._results.append(result)

    def publish(self, event: ActivityEvent) -> None:
        self._events.append(event)

    def agent_metrics(self, agent_id: str) -> dict[str, Any]:
        own = [result for result in self._results if result.agent_id == agent_id]
        completed = sum(result.status == "SUCCESS" for result in own)
        failed = sum(result.status in ("FAILED", "REJECTED") for result in own)
        cancelled = sum(result.status == "CANCELLED" for result in own)
        total = len(own)
        durations = [result.metrics.duration_seconds for result in own]
        return {
            "total": total,
            "completed": completed,
            "running": total - completed - failed - cancelled,
            "failed": failed,
            "cancelled": cancelled,
            "successRate": completed / total if total else 0.0,
            "avgDurationSec": sum(durations) / total if total else 0.0,
            "avgRevisions": 0.0,
            "humanApprovalRate": None,
            "testPassRate": 0.0,
            "ciPassRate": 0.0,
            "promptTokens": sum(r.metrics.prompt_tokens for r in own),
            "completionTokens": sum(r.metrics.completion_tokens for r in own),
            "modelCalls": sum(r.metrics.model_calls for r in own),
        }

    def overview(self) -> dict[str, Any]:
        return {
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
            "aiReview": {
                "firstPassRate": 0.0,
                "avgRounds": 0.0,
                "escalationRate": 0.0,
                "stagnationRate": 0.0,
                "gates": 0,
                "escalations": 0,
            },
        }

    def events(self) -> list[ActivityEvent]:
        return list(self._events)

    def project_outcomes(self, project_id: str) -> dict[str, Any]:
        return {}

    def record_approval_decision(self, **kwargs: Any) -> None:
        self._decisions.append(kwargs)


def _skill_body(text: str) -> str:
    """A SKILL.md's instruction body: the text minus YAML frontmatter.

    The frontmatter (name/description) is catalogue metadata for
    humans and tooling; agents consume the body. A file without
    frontmatter is used as-is.
    """
    stripped = text.lstrip()
    if not stripped.startswith("---"):
        return text.strip()
    lines = stripped.splitlines()
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return "\n".join(lines[index + 1 :]).strip()
    return text.strip()


def _load_metrics() -> Any:
    """Use asf.evaluation's service when importable; otherwise the fallback."""
    for module_name in ("asf.evaluation", "asf.evaluation.service", "asf.evaluation.metrics"):
        try:
            module = importlib.import_module(module_name)
        except Exception:  # nosec B112
            continue
        for class_name in ("MetricsService", "EvaluationService"):
            cls = getattr(module, class_name, None)
            if cls is None:
                continue
            instance = None
            for kwargs in ({"clock": lambda: datetime.now(UTC)}, {}):
                try:
                    instance = cls(**kwargs)
                    break
                except Exception:  # nosec B112
                    continue
            if instance is None:
                continue
            if all(
                hasattr(instance, name)
                for name in ("agent_metrics", "overview", "events", "project_outcomes")
            ):
                return instance
    return _FallbackMetrics()


def _language_pack_path(projects: Path, pack: str) -> Path:
    path = rule_root(projects) / "languages" / f"{pack}.md"
    return path if path.is_file() else projects / "rules" / "languages" / f"{pack}.md"


class DemoFactoryService(FactoryService):
    """FactoryService with demo-scenario defaults for HTTP-started runs.

    The scripted demo has exactly one task item (``T1``) on ref ``main`` and a
    deterministic test command, so a caller that starts a run over HTTP with
    only a requirement still gets a runnable workflow. Caller-supplied inputs
    and context always win; real deployments supply these values from the
    project/task data instead of relying on these defaults.
    """

    _preflight: Any = None
    _STEP_DEFAULTS: dict[str, dict[str, Any]] = {
        "implement": {"taskItemId": "T1", "ref": "main"},
        "review": {"taskItemId": "T1", "ref": "main"},
        "test": {"taskItemId": "T1", "ref": "main"},
    }

    def __init__(
        self,
        *args: Any,
        projects_dir: Path | None = None,
        skills_dir: Path | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        # Set by build_demo from the platform config (the artifact-
        # review agent's maxReviewRounds setting); kept off the
        # constructor to stay within the parameter limit.
        self._max_review_rounds: int | None = None
        self._agent_skill_settings = AgentSkillSettings()
        self._agent_rule_settings = AgentRuleSettings()
        self._llm_profiles = LlmProfiles()
        self._reload_test_configuration: Callable[[str], list[list[str]]] | None = None
        self._projects_dir = projects_dir
        # The skills catalogue lives at the repository root beside
        # projects/ and templates/; tests may point it elsewhere.
        self._skills_dir = (
            skills_dir if skills_dir is not None else Path(__file__).resolve().parents[3] / "skills"
        )

    def _project_skills(self, project_id: str) -> list[dict[str, str]]:
        profile = self._project_profiles.get(project_id) or {}
        return resolve_project_skills(profile, project_id, self._skills_dir, _skill_body)

    def _default_test_commands(self, project_id: str) -> list[list[str]]:
        """The project's configured test commands, else the demo default.

        A project with a local workspace (``repository.path``) normally
        configures its real test command under
        ``configuration.testCommands`` in its profile; that command then
        runs for real in the project folder via the local sandbox.
        """
        profile = self._project_profiles.get(project_id) or {}
        configuration = profile.get("configuration")
        commands = configuration.get("testCommands") if isinstance(configuration, dict) else None
        if isinstance(commands, list) and _is_valid_command_list(commands):
            from asf.agents.test.agent import checked_test_commands, serialize_test_commands

            return serialize_test_commands(checked_test_commands(commands))
        inferred = self._infer_test_commands(project_id, profile)
        if inferred is not None:
            return inferred
        if self._projects_dir is None:
            return [["python", "-m", "pytest", "-q"]]
        return []

    def _infer_test_commands(
        self, project_id: str, profile: Mapping[str, Any]
    ) -> list[list[str]] | None:
        view = self._projects.get(project_id) or {}
        technologies = view.get("technologies") or profile.get("technologies") or ()
        if not isinstance(technologies, (list, tuple)):
            return None
        for tech in technologies:
            if not isinstance(tech, str):
                continue
            inferred = self._TECHNOLOGY_TEST_COMMANDS.get(tech.strip().lower())
            if inferred is not None:
                return [list(cmd) for cmd in inferred]
        return None

    _TECHNOLOGY_TEST_COMMANDS: dict[str, tuple[tuple[str, ...], ...]] = {
        "python": (("python", "-m", "pytest", "-q"),),
        "fastapi": (("python", "-m", "pytest", "-q"),),
        "pytest": (("python", "-m", "pytest", "-q"),),
        "django": (("python", "-m", "pytest", "-q"),),
        "typescript": (("npm", "test"),),
        "ts": (("npm", "test"),),
        "react": (("npm", "test"),),
        "node": (("npm", "test"),),
        "vitest": (("npx", "vitest", "run"),),
        "jest": (("npx", "jest"),),
        "java": (("mvn", "test"),),
        "maven": (("mvn", "test"),),
        "gradle": (("gradle", "test"),),
        "spring": (("mvn", "test"),),
        "csharp": (("dotnet", "test"),),
        "c#": (("dotnet", "test"),),
        "dotnet": (("dotnet", "test"),),
        ".net": (("dotnet", "test"),),
    }

    # Shared review standards per language, as ``rules/languages/<pack>.md``
    # in the common rules directory. A profile technology token selects the
    # pack(s) the project is reviewed against; frameworks that imply a
    # language (react -> typescript) map to that language's pack.
    _LANGUAGE_PACK_ORDER: tuple[str, ...] = ("java", "typescript", "csharp")
    _TECHNOLOGY_TO_PACK: dict[str, str] = {
        "java": "java",
        "typescript": "typescript",
        "ts": "typescript",
        "react": "typescript",
        "csharp": "csharp",
        "c#": "csharp",
        "dotnet": "csharp",
        ".net": "csharp",
    }

    def _language_rule_packs(self, project_id: str) -> list[str]:
        """Shared language rule packs selected by the project's stack."""
        if self._projects_dir is None:
            return []
        view = self._projects.get(project_id) or {}
        technologies = view.get("technologies")
        if not isinstance(technologies, list):
            return []
        selected = {
            self._TECHNOLOGY_TO_PACK[token.strip().lower()]
            for token in technologies
            if isinstance(token, str) and token.strip().lower() in self._TECHNOLOGY_TO_PACK
        }
        packs: list[str] = []
        for pack in self._LANGUAGE_PACK_ORDER:
            if pack not in selected:
                continue
            path = _language_pack_path(self._projects_dir, pack)
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue  # A missing shared pack must not block other runs.
            if text.strip():
                packs.append(text.strip())
        return packs

    def _review_rules(self, project_id: str) -> str:
        profile = self._project_profiles.get(project_id) or {}
        return project_rules_text(
            self._language_rule_packs(project_id), profile, project_id, self._projects_dir
        )

    def _build_initial_context(self, project_id: str, context: Any) -> dict[str, Any]:
        merged: dict[str, Any] = {
            "project": {"testCommands": self._default_test_commands(project_id)},
        }
        profile = self._project_profiles.get(project_id) or {}
        _apply_project_profile_context(self, merged["project"], profile, project_id)
        attach_design_budget(merged["project"], profile)
        for key, value in dict(context or {}).items():
            if key == "project" and isinstance(value, dict):
                merged["project"] = {**merged["project"], **value}
            else:
                merged[key] = value
        merged["project"]["agentSkills"] = agent_skill_snapshot(self)
        merged["project"]["agentRules"] = self._resolve_agent_rules(merged["project"])
        return merged

    def _resolve_agent_rules(self, project: dict[str, Any]) -> dict[str, str]:
        settings = getattr(self, "_agent_rule_settings", None)
        if settings is None:
            return {}
        baseline = project.get("reviewRules")
        project_rules = baseline if isinstance(baseline, str) else ""
        return resolve_agent_rules(
            rule_root(self._projects_dir), settings.snapshot(), project_rules
        )

    def start_run(
        self,
        task_id: str,
        project_id: str,
        inputs: Any = None,
        context: Any = None,
    ) -> Any:
        merged_inputs: dict[str, Any] = {
            step: dict(values) for step, values in self._STEP_DEFAULTS.items()
        }
        for step, values in dict(inputs or {}).items():
            merged_inputs[step] = {**merged_inputs.get(step, {}), **dict(values)}
        _sync_code_step_refs(merged_inputs, inputs, context)
        merged_context = self._build_initial_context(project_id, context)
        return super().start_run(
            task_id,
            project_id,
            inputs=merged_inputs,
            context=_with_review_rounds(merged_context, self._max_review_rounds),
        )


def _sync_code_step_refs(
    merged_inputs: dict[str, Any],
    inputs: Any,
    context: Any,
) -> None:
    ctx_target = context.get("targetBranch") if isinstance(context, Mapping) else None
    raw_impl = inputs.get("implement") if isinstance(inputs, Mapping) else None
    impl_ref = raw_impl.get("ref") if isinstance(raw_impl, Mapping) else None
    selected_ref = ctx_target or impl_ref
    if not isinstance(selected_ref, str) or not selected_ref.strip():
        return
    clean_ref = selected_ref.strip()
    for code_step in ("implement", "review", "test"):
        if code_step in merged_inputs:
            merged_inputs[code_step]["ref"] = clean_ref


def _project_writer(
    projects_dir: Path,
    *,
    overwrite: bool = False,
) -> Callable[[ProjectProfile], None]:
    """Persist dashboard-managed projects as ``projects/<id>.yaml``.

    The written file is a regular project profile: it goes through the same
    secret scan as hand-written files (literal secrets are rejected; use
    ``{env: VAR}`` references), and the loader picks it up on the next start
    because its stem equals the profile id. ``overwrite`` is for edits of an
    existing project; creation refuses to clobber a file.
    """

    def write(profile: ProjectProfile) -> None:
        data = profile.to_contract()
        if scan_secrets(data):
            raise ValueError(
                "Project profile contains literal secrets; use {env: VAR} references instead",
            )
        path = projects_dir / f"{profile.id}.yaml"
        if path.exists() and not overwrite:
            raise ValueError(f"Project file already exists: {path.name}")
        path.write_text(
            yaml.safe_dump(data, sort_keys=False),
            encoding="utf-8",
        )

    return write


def _project_remover(projects_dir: Path) -> Callable[[str], None]:
    """Delete ``projects/<id>.yaml`` for a dashboard-deleted project."""

    def remove(project_id: str) -> None:
        (projects_dir / f"{project_id}.yaml").unlink(missing_ok=True)

    return remove


def _profile_root(profile: ProjectProfile) -> str | None:
    path = profile.repository.get("path")
    return path if isinstance(path, str) and path.strip() else None


def _profile_workspace_settings(profile: ProjectProfile) -> ProjectWorkspaceSettings:
    """The profile's local-folder behaviour (repository.workspaceMode).

    The shared configuration helpers validate the keys, so a bad
    value in a profile file fails the assembly loudly, exactly like
    the sandbox settings below.
    """
    return ProjectWorkspaceSettings(
        mode=workspace_mode_of(profile.repository),
        keep_changes_on_failure=keep_changes_on_failure_of(profile.repository),
    )


def _is_valid_command_list(commands: Any) -> bool:
    from asf.agents.test.agent import checked_test_commands

    try:
        checked_test_commands(commands)
    except ValueError:
        return False
    return True


def _parse_sandbox_env(raw_env: Any, project_id: str) -> dict[str, str]:
    if raw_env is None:
        return {}
    if not isinstance(raw_env, dict):
        raise ValueError(f"Project {project_id}: configuration.testEnv must be a map")
    extra: dict[str, str] = {}
    for name, value in raw_env.items():
        if isinstance(value, dict) and set(value) == {"env"}:
            extra[str(name)] = SecretRef(env=str(value["env"])).resolve()
        elif isinstance(value, str):
            extra[str(name)] = value
        else:
            raise ValueError(
                f"Project {project_id}: configuration.testEnv.{name} must"
                " be a string or an {env: NAME} reference",
            )
    return extra


def _parse_sandbox_allowlist(raw_allowlist: Any, project_id: str) -> tuple[str, ...]:
    if raw_allowlist is None:
        return ()
    if not isinstance(raw_allowlist, list) or not all(
        isinstance(name, str) for name in raw_allowlist
    ):
        raise ValueError(
            f"Project {project_id}: configuration.testEnvAllowlist must be a list of names",
        )
    return tuple(raw_allowlist)


def _parse_sandbox_limits(raw_limits: Any, project_id: str) -> SandboxResourceLimits | None:
    if raw_limits is None:
        return None
    if not isinstance(raw_limits, dict):
        raise ValueError(f"Project {project_id}: configuration.sandboxLimits must be a map")

    def _limit(key: str) -> int | None:
        value = raw_limits.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(
                f"Project {project_id}: configuration.sandboxLimits.{key}"
                " must be a positive integer",
            )
        return value

    return SandboxResourceLimits(
        cpu_seconds=_limit("cpuSeconds"),
        memory_bytes=_limit("memoryBytes"),
        max_processes=_limit("maxProcesses"),
    )


def _python_source(raw: object) -> str:
    if raw == "backend":
        return "backend"
    if raw is None or raw == "inherit":
        return "PATH"
    return "sandboxPython"


def _profile_sandbox_settings(profile: ProjectProfile) -> SandboxSettings | None:
    """Extracts a local project's sandbox settings from its profile."""
    configuration = profile.configuration
    raw_env = configuration.get("testEnv")
    raw_allowlist = configuration.get("testEnvAllowlist")
    raw_limits = configuration.get("sandboxLimits")
    raw_python = configuration.get("sandboxPython")
    if raw_env is None and raw_allowlist is None and raw_limits is None and raw_python is None:
        return None
    return SandboxSettings(
        env_allowlist=_parse_sandbox_allowlist(raw_allowlist, profile.id),
        env_extra=_parse_sandbox_env(raw_env, profile.id),
        resource_limits=_parse_sandbox_limits(raw_limits, profile.id),
        python_executable=resolve_sandbox_python(raw_python, project_id=profile.id),
        python_source=_python_source(raw_python),
    )


def _apply_project_profile_context(
    service: DemoFactoryService,
    project: dict[str, Any],
    profile: Mapping[str, Any],
    project_id: str,
) -> None:
    configuration = profile.get("configuration")
    if isinstance(configuration, dict):
        for key in ("testStepTimeoutSeconds", "testSelection"):
            if configuration.get(key) is not None:
                project[key] = configuration[key]
    tech = profile.get("technology")
    if tech:
        project["technology"] = tech
    review_rules = service._review_rules(project_id)
    if review_rules:
        project["reviewRules"] = review_rules
    skills = service._project_skills(project_id)
    if skills:
        project["skills"] = skills
        project["enabledSkills"] = [skill["id"] for skill in skills]


def _reload_project_test_configuration(
    service: DemoFactoryService, workspace: LocalWorkspace, projects_dir: Path, project_id: str
) -> list[list[str]]:
    from asf.agents.test.agent import checked_test_commands

    current = service._project_profiles[project_id]
    loaded = load_projects(projects_dir)[project_id]
    configuration = dict(current.get("configuration") or {})
    for key in (
        "sandboxPython",
        "testCommands",
        "stackRoots",
        "testStepTimeoutSeconds",
        "testSelection",
    ):
        if key in loaded.configuration:
            configuration[key] = loaded.configuration[key]
        else:
            configuration.pop(key, None)
    updated = {**current, "configuration": configuration}
    profile = ProjectProfile.model_validate(updated)
    settings = _profile_sandbox_settings(profile)
    raw_commands = configuration.get("testCommands")
    if raw_commands is not None and raw_commands != []:
        checked_test_commands(raw_commands)
    service._project_profiles[project_id] = updated
    workspace.set_sandbox_settings(project_id, settings)
    preflight = getattr(service, "_preflight", None)
    if preflight is not None and hasattr(preflight, "invalidate"):
        preflight.invalidate(project_id)
    return service._default_test_commands(project_id)


def _max_review_rounds_of(platform: PlatformConfig) -> int:
    """The per-run AI review round cap from the reviewer agent's settings."""
    agent = platform.agents.get("artifact-review")
    raw = agent.settings.get("maxReviewRounds") if agent is not None else None
    return raw if type(raw) is int and raw >= 1 else DEFAULT_MAX_REVIEW_ROUNDS


def _with_review_rounds(context: dict[str, Any], rounds: int | None) -> dict[str, Any]:
    """The run context with the AI review round cap baked in."""
    if rounds is None:
        return context
    approval = dict(context.get("approval") or {})
    approval["maxReviewRounds"] = rounds
    return {**context, "approval": approval}


@dataclass(frozen=True)
class _RegistryDeps:
    runtime: AgentRuntime
    platform: PlatformConfig
    templates_dir: Path
    workspace: LocalWorkspace
    repository: RepositoryPort
    sandbox: SandboxPort


def _build_registry(deps: _RegistryDeps) -> AgentRegistry:
    # The live map's tap must be the agents' default before any agent
    # is constructed: BaseAgent picks it up when wrapping its gateway.
    if live_map_enabled():
        install_live_map(deps.platform.budget)
    runtime = deps.runtime
    platform = deps.platform
    templates_dir = deps.templates_dir
    registry = AgentRegistry()
    registry.register(build_spec_agent(runtime, platform, templates_dir))
    registry.register(build_plan_agent(runtime, platform, templates_dir))
    registry.register(build_review_agent(runtime, platform, templates_dir))
    registry.register(build_artifact_review_agent(runtime, platform, templates_dir))
    _register_workspace_agents(registry, deps)
    return registry


def _register_bound(registry: AgentRegistry, deps: _RegistryDeps, agent: Any, role: str) -> None:
    registry.register(_WorkspaceBindingAgent(agent, deps.workspace, role=role))


def _register_workspace_agents(registry: AgentRegistry, deps: _RegistryDeps) -> None:
    runtime = deps.runtime
    platform = deps.platform
    templates_dir = deps.templates_dir
    task = build_task_agent(runtime, platform, templates_dir, deps.repository)
    _register_bound(registry, deps, task, "task")
    implement = build_implement_agent(runtime, platform, templates_dir, deps.repository)
    _register_bound(registry, deps, implement, "implement")
    test = build_test_agent(runtime, platform, templates_dir, deps.sandbox)
    _register_bound(registry, deps, test, "test")
    fix = build_fix_agent(runtime, platform, templates_dir, deps.repository)
    _register_bound(registry, deps, fix, "fix")


def _attach_demo_preflight(
    service: DemoFactoryService,
    sandbox: SandboxPort,
    workspace: LocalWorkspace,
    model_settings: ModelSettings,
) -> None:
    from asf.orchestrator.preflight_port import SandboxProviderPreflight

    if service._projects_dir is not None:
        service._reload_test_configuration = partial(
            _reload_project_test_configuration, service, workspace, service._projects_dir
        )
    service._preflight = SandboxProviderPreflight(
        sandbox=sandbox,
        workspace=workspace,
        model_settings=model_settings,
    )


def _load_workflow_bundle(root: Path) -> tuple[Any, tuple[Any, ...]]:
    wf_dir = root / "workflow-definitions"
    all_workflows = load_workflows(wf_dir)
    definition = all_workflows.get("software-development") or load_workflow(
        wf_dir / "software-development.yaml"
    )
    extra = tuple(wf for wf_id, wf in all_workflows.items() if wf_id != definition.id)
    return definition, extra


def build_demo(
    data_dir: Path,
    *,
    store: ExecutionStore | None = None,
    ephemeral: bool = False,
) -> tuple[FactoryService, Orchestrator, Any]:
    """Assemble store, engine (all eight agents), and dashboard service.

    ``data_dir`` anchors the dashboard-managed files (model settings,
    hosting tokens) — it implies no database file. Store selection:
    an explicit ``store`` wins; ``ephemeral=True`` runs on an
    in-memory store (state is lost on restart — tests and throwaway
    demos only); otherwise the store is MariaDB configured through
    the ``ASF_MARIADB_*`` environment variables, and a missing
    ``ASF_MARIADB_PASSWORD`` is a loud configuration error, never a
    silent fallback.
    """
    root = Path(asf.__file__).resolve().parents[2]
    templates_dir = root / "templates"
    platform = load_platform_config(root / "config")
    projects_dir = root / "projects"
    projects = load_projects(projects_dir)
    definition, extra_definitions = _load_workflow_bundle(root)

    def clock() -> datetime:
        return datetime.now(UTC)

    def new_id() -> str:
        return str(uuid4())

    # UI-managed model provider settings: in the data directory, so
    # a provider/key configured in the dashboard survives restarts.
    settings_override = os.environ.get("ASF_MODEL_SETTINGS_FILE")
    settings_path = (
        Path(settings_override) if settings_override else data_dir / MODEL_SETTINGS_FILENAME
    )
    model_settings = ModelSettings(settings_path)
    # Per-project hosting tokens entered in the dashboard, kept beside
    # the run DB like the model settings — never in the project YAML.
    tokens_override = os.environ.get("ASF_HOSTING_TOKENS_FILE")
    hosting_tokens = HostingTokens(
        Path(tokens_override) if tokens_override else data_dir / HOSTING_TOKENS_FILENAME,
    )
    runtime = AgentRuntime(
        models=ConcurrencyLimitedGateway(
            SettingsRoutingGateway(
                model_settings,
                DemoRoutingGateway(templates_dir),
            ),
            max_concurrent=platform.execution.max_concurrent_model_calls,
        ),
        clock=clock,
        new_id=new_id,
    )
    # Local workspace: projects whose profile carries repository.path get
    # real filesystem repository/sandbox adapters (agents read the actual
    # files, change sets land in the folder, test commands really run);
    # every other project keeps the in-memory/scripted fakes.
    # Per repository.workspaceMode, a run either gets a per-run git
    # worktree under the data directory or edits the folder directly
    # under an undo journal kept beside it; see asf.tools.worktree
    # and asf.tools.journal for the state conventions.
    worktrees = GitWorktreeWorkspace(data_dir / "worktrees")
    workspace = LocalWorkspace(
        {
            profile.id: root_path
            for profile in projects.values()
            if (root_path := _profile_root(profile)) is not None
        },
        sandbox_settings={
            profile.id: settings
            for profile in projects.values()
            if (settings := _profile_sandbox_settings(profile)) is not None
        },
        worktrees=worktrees,
        direct=DirectWorkspace(
            journals=JournalStore(data_dir / "journals"),
            settings={
                profile.id: _profile_workspace_settings(profile) for profile in projects.values()
            },
        ),
    )
    repository, sandbox = build_map_tool_ports(workspace)
    deps = _RegistryDeps(runtime, platform, templates_dir, workspace, repository, sandbox)
    registry = _build_registry(deps)

    if store is None:
        store = InMemoryStore() if ephemeral else _mariadb_store_from_env()
    metrics = wrap_live_map_publisher(_load_metrics())
    # Hosting actions (Phase 8): projects whose profile links a GitLab /
    # GitHub repository (repository.url + provider, token from the
    # environment) get real push / change-request / pipeline behavior at
    # the CI and merge steps; other projects keep the no-op success.
    # Profiles are read through the service, which only exists after the
    # engine — the actions run on ticks, long after this assembly, so a
    # late-bound lookup is safe.
    service_ref: dict[str, FactoryService] = {}

    def profile_of(project_id: str) -> Mapping[str, Any] | None:
        service = service_ref.get("service")
        return service._project_profiles.get(project_id) if service else None

    engine = Orchestrator(
        definition,
        registry,
        clock=clock,
        new_id=new_id,
        store=store,
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
        # Bounded rework: a CHANGES_REQUESTED review or a FAIL test verdict
        # routes the CODE (with the review / test report attached) to the
        # Fix agent and re-runs review + test, up to 3 fixes per task item;
        # beyond that the run escalates for a human instead of dying at the
        # quality gate. Without this policy the engine stops the run on the
        # first failing verdict.
        code_loop=CodeLoopPolicy(max_fixes=platform.code_loop.max_fixes),
        budget=RunBudget(
            max_prompt_tokens=platform.budget.max_prompt_tokens,
            max_completion_tokens=platform.budget.max_completion_tokens,
            max_model_calls=platform.budget.max_model_calls,
        ),
        actions=build_map_hosting_actions(profile_of, clock, hosting_tokens.get, workspace),
        events=metrics if hasattr(metrics, "publish") else None,
        metrics=metrics if hasattr(metrics, "record") else None,
    )
    register_workflows(engine, extra_definitions)

    def on_created(profile: ProjectProfile) -> None:
        _project_writer(projects_dir)(profile)
        workspace.set_root(profile.id, _profile_root(profile))
        workspace.set_sandbox_settings(
            profile.id,
            _profile_sandbox_settings(profile),
        )
        workspace.set_workspace_settings(profile.id, _profile_workspace_settings(profile))

    def on_updated(profile: ProjectProfile) -> None:
        _project_writer(projects_dir, overwrite=True)(profile)
        workspace.set_root(profile.id, _profile_root(profile))
        workspace.set_sandbox_settings(
            profile.id,
            _profile_sandbox_settings(profile),
        )
        workspace.set_workspace_settings(profile.id, _profile_workspace_settings(profile))

    def on_deleted(project_id: str) -> None:
        _project_remover(projects_dir)(project_id)
        workspace.remove(project_id)

    def record_journal_outcome(outcome: RunWorkspaceOutcome) -> None:
        """Lands a direct-mode journal outcome on the run's event trail."""
        message = (
            f"Direct workspace journal {outcome.journal_state} "
            f"({len(outcome.files_written)} file(s) written)"
        )
        if outcome.conflicts:
            message += (
                "; not reverted because the user edited them after ASF "
                f"wrote them: {', '.join(outcome.conflicts)}"
            )
        record_engine_event(
            engine,
            outcome.run_id,
            ("WORKSPACE_JOURNAL", message),
            metadata={
                "workspaceMode": outcome.mode,
                "journalState": outcome.journal_state,
                "filesWritten": list(outcome.files_written),
                "conflicts": list(outcome.conflicts),
            },
        )

    def on_terminal(run_id: str, project_id: str, stage: str) -> None:
        outcome = workspace.finish_run(project_id, run_id, stage)
        if outcome is not None:
            record_journal_outcome(outcome)

    service = DemoFactoryService(
        engine,
        projects=projects,
        metrics=metrics,
        store=store,
        reviewer="dashboard",
        clock=clock,
        projects_dir=projects_dir,
        on_project_created=on_created,
        on_project_updated=on_updated,
        on_project_deleted=on_deleted,
        model_settings=model_settings,
        hosting_tokens=hosting_tokens,
        # Auto-splitting runs on the same routed gateway as the
        # agents, so it uses the configured provider and shared
        # model; with the scripted provider its JSON validation
        # fails and the service falls back to running the task
        # whole (the failure is shown on the run).
        decomposer=RequirementDecomposer(runtime.models),
        max_concurrent_runs=platform.execution.max_concurrent_runs,
        stall_seconds=platform.execution.watchdog.stall_seconds,
        on_run_terminal=on_terminal,
        workspace_view=workspace.run_workspace_view,
    )
    service._agent_skill_settings = AgentSkillSettings(data_dir / "agent-skills.json")
    service._agent_rule_settings = AgentRuleSettings(data_dir / "agent-rules.json")
    # Named LLM endpoints from the LLM page, beside the model settings.
    service._llm_profiles = LlmProfiles.at(data_dir)
    service._max_review_rounds = _max_review_rounds_of(platform)
    _attach_demo_preflight(service, sandbox, workspace, model_settings)
    service_ref["service"] = service
    wire_production_integration(engine, profile_of, hosting_tokens.get, workspace)

    # Startup sweep: worktrees whose run ended FAILED/CANCELLED (or
    # whose run the store no longer knows) while the backend was down
    # are orphans — remove them before anything drives again. Direct
    # mode journals get the same treatment: an active journal whose
    # run is unknown or ended FAILED/CANCELLED is closed (reverted,
    # or kept when the project keeps changes on failure).
    def _stage_of(run_id: str) -> str | None:
        try:
            execution = store.get_execution(run_id)
        except Exception:
            return "ACTIVE"  # cannot tell: never delete on doubt
        if execution is None:
            return None
        stage = execution.state.stage
        terminal = {"COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED", "CANCELLED"}
        return stage if stage in terminal else "ACTIVE"

    try:
        workspace.sweep_orphans(_stage_of)
        for swept in workspace.sweep_journals(_stage_of):
            if store.get_execution(swept.run_id) is not None:
                record_journal_outcome(swept)
    except Exception:
        logger.exception("Startup orphan sweep failed")
    start_service_retention_loop(worktrees, service, store)
    return service, engine, store


DB_CONFIG_GUIDANCE = """\
No execution store is configured. ASF stores runs in MariaDB —
there is no file-based store anymore. To run the backend:

  1. Start a MariaDB server and create an account with rights on
     its database, e.g.:
       CREATE USER 'asf'@'127.0.0.1' IDENTIFIED BY '<password>';
       GRANT ALL PRIVILEGES ON asf.* TO 'asf'@'127.0.0.1';
  2. Put the connection in a repo-root .env file (see .env.example):
       ASF_MARIADB_PASSWORD=<password>
     ASF_MARIADB_HOST / ASF_MARIADB_PORT / ASF_MARIADB_USER /
     ASF_MARIADB_DATABASE override the defaults 127.0.0.1 / 3306 /
     asf / asf when set.
  3. Re-run:  python -m asf.api.demo --port 8000

For a throwaway run with no persistence at all, pass --ephemeral
(state is kept in memory and lost when the backend stops)."""


def _mariadb_store_from_env() -> MariaDbExecutionStore:
    """The production store, from ASF_MARIADB_* environment variables.

    The password is the one setting with no usable default; without
    it the configuration is incomplete and starting anyway would
    either fail opaquely inside the driver or — worse — silently
    fall back to throwaway storage, so refuse with guidance.
    """
    config = MariaDbConfig.from_env()
    if not config.password:
        raise ValueError(DB_CONFIG_GUIDANCE)
    return MariaDbExecutionStore(config)


def _resolve_data_dir(*, selftest: bool) -> Path:
    """Where the dashboard-managed files (settings, tokens) live.

    Serving uses ``<repo>/data`` regardless of the directory the
    backend is started from, so a configured provider/key survives
    restarts; the headless selftest uses a throwaway temp directory
    so it never touches the real settings.
    """
    if selftest:
        return Path(tempfile.mkdtemp(prefix="asf-api-demo-"))
    root = Path(asf.__file__).resolve().parents[2]
    return root / "data"


def _load_dotenv(path: Path) -> bool:
    """Load ``KEY=VALUE`` pairs from a repo-root ``.env`` into the environment.

    Real environment variables win — the file is a local-development
    convenience so settings like ``ASF_MARIADB_PASSWORD`` do not have to be
    re-typed every run. ``.env`` is git-ignored (see ``.env.example`` for
    the supported keys); it must never be committed.
    """
    if not path.is_file():
        return False
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)
    return True


def configure_logging(log_dir: Path | None = None, *, dotenv_path: Path | None = None) -> None:
    """Send ASF's own log lines to this process's console.

    The full setup (context fields, redaction, and the rotating
    file handler when ``log_dir`` is given) lives in
    :mod:`asf.logging_setup`; this stays as the entry callers and
    tests import from the demo module.
    """
    logging_setup.configure_logging(log_dir, dotenv_path=dotenv_path)


def main() -> None:
    dotenv_path = Path(asf.__file__).resolve().parents[2] / ".env"
    loaded = _load_dotenv(dotenv_path)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--ephemeral",
        action="store_true",
        help="Run on an in-memory store: ALL state is lost when the "
        "backend stops (tests and throwaway demos only)",
    )
    parser.add_argument(
        "--selftest",
        action="store_true",
        help="Run one headless end-to-end run instead of serving HTTP",
    )
    args = parser.parse_args()
    data_dir = _resolve_data_dir(selftest=args.selftest)
    configure_logging(data_dir / "logs", dotenv_path=dotenv_path if loaded else None)
    try:
        service, engine, store = build_demo(
            data_dir,
            ephemeral=args.ephemeral or args.selftest,
        )
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2) from error
    if isinstance(store, MariaDbExecutionStore):
        config = MariaDbConfig.from_env()
        db_label = f"mariadb {config.user}@{config.host}:{config.port}/{config.database}"
    else:
        db_label = "in-memory (EPHEMERAL: all state is lost on restart)"
        print(
            "WARNING: ephemeral in-memory store — runs, approvals and "
            "history will be LOST when this process stops.",
            file=sys.stderr,
        )
    try:
        if args.selftest:
            raise SystemExit(run_selftest(service, engine))
        import uvicorn

        # Runs left mid-flight by a previous backend process (restart,
        # crash) pick themselves up to their next approval gate.
        service.drive_active_runs()
        print(f"Dashboard API on http://127.0.0.1:{args.port} (db: {db_label})")
        print("Dashboard: set VITE_API_BASE_URL to that URL and run the frontend dev server.")
        # Bound the graceful shutdown: the dashboard holds a server-sent
        # events stream open for as long as its tab lives, and uvicorn
        # otherwise waits for it forever on Ctrl+C ("Waiting for
        # connections to close"). Five seconds of grace, then the
        # remaining connections close and the process exits; run state
        # lives in the store and mid-flight runs heal on the next boot.
        uvicorn.run(
            register_map_routes(create_app(service), service),
            host="127.0.0.1",
            port=args.port,
            timeout_graceful_shutdown=5,
        )
    finally:
        store.close()


if __name__ == "__main__":
    main()
