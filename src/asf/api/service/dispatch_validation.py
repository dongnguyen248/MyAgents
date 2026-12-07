"""Validation helpers for workflow profiles, delivery modes, and direct-push pre-flight."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from asf.common.constants.workflow import (
    DEFAULT_WORKFLOW_PROFILE,
    DELIVERY_MODE_DIRECT_PUSH,
    DELIVERY_MODES,
    WORKFLOW_PROFILE_FULL,
    WORKFLOW_PROFILES,
)
from asf.configuration.project import default_workflow_profile_of, delivery_mode_of
from asf.tools.branch_integration import BranchIntegrationError, is_git_directory
from asf.tools.direct_push import direct_push_preflight


def _validate_choice(raw: Any, allowed: tuple[str, ...], field: str) -> str:
    if not isinstance(raw, str) or raw not in allowed:
        raise ValueError(f"{field} must be one of: {', '.join(allowed)}")
    return raw


def resolve_profile_and_delivery(
    profile_cfg: Mapping[str, Any],
    context: dict[str, Any],
) -> tuple[str | None, str | None]:
    """Validate and apply workflowProfile and deliveryMode onto run context."""
    repo = profile_cfg.get("repository")
    repo_map = repo if isinstance(repo, Mapping) else {}
    raw_wf = context.get("workflowProfile")
    if raw_wf is not None:
        wf_profile: str | None = _validate_choice(raw_wf, WORKFLOW_PROFILES, "workflowProfile")
    else:
        default_wf = default_workflow_profile_of(repo_map)
        wf_profile = default_wf if default_wf != DEFAULT_WORKFLOW_PROFILE else None
    raw_dm = context.get("deliveryMode")
    delivery = (
        _validate_choice(raw_dm, DELIVERY_MODES, "deliveryMode")
        if raw_dm is not None
        else delivery_mode_of(repo_map)
    )
    if wf_profile is not None:
        context["workflowProfile"] = wf_profile
    if delivery is not None:
        context["deliveryMode"] = delivery
    return wf_profile, delivery


def validate_direct_push_start(
    profile_cfg: Mapping[str, Any],
    context: Mapping[str, Any],
) -> None:
    """Fail closed before run start if direct-push prerequisites are not met."""
    if context.get("deliveryMode") != DELIVERY_MODE_DIRECT_PUSH:
        return
    target = context.get("targetBranch")
    if not isinstance(target, str) or not target.strip():
        raise ValueError("deliveryMode 'direct-push' requires a targetBranch")
    repo = profile_cfg.get("repository")
    raw_path = repo.get("path") if isinstance(repo, Mapping) else None
    repo_path = Path(str(raw_path).strip()) if raw_path and str(raw_path).strip() else None
    if repo_path is None or not is_git_directory(repo_path):
        raise ValueError("deliveryMode 'direct-push' requires a valid Git repository")
    try:
        direct_push_preflight(repo_path, target.strip())
    except BranchIntegrationError as err:
        raise ValueError(err.message) from None


def _ensure_string_list(value: Any) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ValueError("skipApprovals must be a list of approval step ids")
    return list(value)


def validate_skip_approvals(value: Any, definition: Any) -> list[str]:
    """Validate and normalize skipApprovals against the active workflow definition."""
    items = _ensure_string_list(value)
    valid = (
        {step.id for step in definition.steps if step.requires_approval}
        if definition is not None
        else set(items)
    )
    if not valid:
        return []
    unknown = sorted({item for item in items if item not in valid})
    if unknown:
        raise ValueError(
            "skipApprovals names steps without an approval gate: "
            + ", ".join(unknown)
            + f" (approval steps: {', '.join(sorted(valid))})"
        )
    return list(dict.fromkeys(items))


def workflow_dispatch_fields(run: Any) -> dict[str, Any]:
    """Additive workflowProfile, deliveryMode, and telemetry fields for workflow views."""
    from asf.orchestrator.run_report import build_run_telemetry

    return {
        "workflowProfile": run.context.get("workflowProfile", "full"),
        "deliveryMode": run.context.get("deliveryMode"),
        "telemetry": build_run_telemetry(run),
    }


def project_delivery_fields(profile: Mapping[str, Any]) -> dict[str, Any]:
    """Additive deliveryMode and defaultWorkflowProfile fields for project views."""
    return {
        "workspaceMode": profile["workspaceMode"],
        "deliveryMode": profile.get("deliveryMode"),
        "defaultWorkflowProfile": profile.get("defaultWorkflowProfile", "full"),
    }


def prepare_dispatch_context(
    service: Any,
    project_id: str,
    inputs: Mapping[str, Any] | None,
    context: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Bake approval context, validate profile/delivery/skipApprovals, and run direct pre-flight."""
    from asf.api.service.approval_context import bake_approval_context

    merged = bake_approval_context(context, service._project_profiles, project_id)
    profile_cfg = service._project_profiles.get(project_id) or {}
    wf_profile, delivery = resolve_profile_and_delivery(profile_cfg, merged)
    selected = (
        service._engine._catalog.resolve(wf_profile, delivery).definition
        if wf_profile or delivery
        else None
    )
    if merged.get("skipApprovals") is not None:
        merged["skipApprovals"] = service._validated_skip_approvals(
            merged["skipApprovals"], definition=selected
        )
    if (tier := service._requirement_tier(inputs)) is not None:
        merged.setdefault("modelTier", tier)
    normalized_inputs, merged = service._prepare_run_branches(project_id, inputs, merged)
    validate_direct_push_start(profile_cfg, merged)
    return normalized_inputs, merged


def guard_split_context(context: Mapping[str, Any] | None) -> dict[str, Any]:
    """Copy split context, force full workflow, and refuse unconfirmed direct-push."""
    base_context = dict(context or {})
    if base_context.get("deliveryMode") == DELIVERY_MODE_DIRECT_PUSH and not base_context.get(
        "confirmSplitDirectPush"
    ):
        raise ValueError(
            "Oversized split tasks cannot silently use direct-push; "
            "use pull-request/merge-target or confirm explicitly"
        )
    base_context["workflowProfile"] = WORKFLOW_PROFILE_FULL
    return base_context
