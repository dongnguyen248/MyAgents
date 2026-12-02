"""Production composition-root wiring for Git/CI integration and Teams reporting."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from asf.configuration.project import (
    ci_timeout_seconds_of,
    required_ci_checks_of,
    teams_webhook_env_of,
)
from asf.contracts.models import AgentRequest
from asf.integrations.hosting.provider_source import ProviderLookup, provider_for_project
from asf.integrations.teams.report_notifier import send_teams_report
from asf.orchestrator.ci_push_state import IntegrationContext
from asf.orchestrator.execution import WorkflowExecution
from asf.tools.branch_integration import is_git_directory

ProfileSource = Callable[[str], Mapping[str, Any] | None]


def _resolve_repo_and_worktree(
    run: WorkflowExecution,
    profile: Mapping[str, Any],
    workspace: Any,
) -> tuple[Path, Path]:
    repo = profile.get("repository")
    raw_path = repo.get("path") if isinstance(repo, Mapping) else None
    repo_path = Path(str(raw_path).strip()) if raw_path and str(raw_path).strip() else None
    if repo_path is None or not is_git_directory(repo_path):
        raise ValueError(f"Project '{run.project_id}' has no valid Git repository path")
    view = workspace.run_workspace_view(run.project_id, run.id) if workspace is not None else None
    raw_wt = view.get("folderPath") if isinstance(view, Mapping) else None
    wt_path = Path(str(raw_wt)) if raw_wt else repo_path
    if not is_git_directory(wt_path):
        raise ValueError(f"Run '{run.id}' workspace is not a valid Git working tree")
    return repo_path, wt_path


def _run_local_retest(engine: Any, run: WorkflowExecution) -> bool:
    try:
        agent = engine._registry.for_type("test")
    except KeyError:
        return False
    req = AgentRequest(
        request_id=engine._new_id(),
        task_id=run.task_id,
        project_id=run.project_id,
        workflow_id=run.definition.get("id", "workflow"),
        agent_id=agent.get_metadata().id,
        context=dict(run.context),
    )
    try:
        result = agent.execute(req)
    except Exception:
        return False
    verdict = result.output.get("verdict") if isinstance(result.output, dict) else None
    return result.status == "SUCCESS" and verdict == "PASS"


def build_production_resolver(
    engine: Any,
    profiles: ProfileSource,
    token_getter: Callable[[str], str | None] | None,
    workspace: Any,
) -> Callable[[WorkflowExecution], IntegrationContext]:
    """Build the production IntegrationContext resolver for ``targetBranch`` runs."""
    lookup = ProviderLookup(profiles=profiles, tokens=token_getter)

    def _resolve(run: WorkflowExecution) -> IntegrationContext:
        profile = profiles(run.project_id) or {}
        repo_path, wt_path = _resolve_repo_and_worktree(run, profile, workspace)
        provider = provider_for_project(run.project_id, lookup)
        return IntegrationContext(
            repo_path=repo_path,
            worktree_path=wt_path,
            provider=provider,
            required_checks=required_ci_checks_of(profile),
            ci_timeout_seconds=ci_timeout_seconds_of(profile),
            retest_fn=lambda r: _run_local_retest(engine, r),
        )

    return _resolve


def build_production_teams_reporter(
    profiles: ProfileSource,
    environ: Mapping[str, str] | None = None,
) -> Callable[[WorkflowExecution], bool | None]:
    """Build the production terminal Teams reporter using ``teamsWebhookEnv``."""

    def _report(run: WorkflowExecution) -> bool | None:
        env_map = environ if environ is not None else os.environ
        profile = profiles(run.project_id) or {}
        env_name = teams_webhook_env_of(profile)
        if env_name is None:
            fallback = env_map.get("ASF_TEAMS_REPORT_WEBHOOK_URL", "").strip()
            if not fallback:
                return None
            return send_teams_report(run, webhook_url=fallback)
        webhook_url = env_map.get(env_name, "").strip()
        return send_teams_report(run, webhook_url=webhook_url)

    return _report


def wire_production_integration(
    engine: Any,
    profiles: ProfileSource,
    token_getter: Callable[[str], str | None] | None,
    workspace: Any,
) -> None:
    """Attach production Git/CI integration and Teams terminal reporting to ``engine``."""
    engine.configure_integration(
        resolver=build_production_resolver(engine, profiles, token_getter, workspace),
        teams_reporter=build_production_teams_reporter(profiles),
    )
