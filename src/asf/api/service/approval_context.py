"""Run-start approval context (Phase 12).

Bakes a project profile's ``configuration.approval`` block into a
new run's context (key ``approval``) so gate resolution at run time
— mode, per-stage overrides, the human policy — reads the profile
as it was when the run started. Kept outside the commands mixin so
the mixin does not grow with the Phase 12 wiring.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from asf.approval.mode import APPROVAL_POLICY_VERSION, parse_approval_overrides
from asf.approval.policy import approval_policy_from_project
from asf.configuration.project import ProjectProfile
from asf.evaluation.models import ApprovalDecisionRecord

logger = logging.getLogger(__name__)

__all__ = [
    "DecisionRecord",
    "approval_context_for",
    "approval_settings_view",
    "bake_approval_context",
    "merge_approval_context",
    "record_decision",
]


def approval_settings_view(approval: Any) -> dict[str, Any]:
    """The dashboard-facing approval fields of a profile approval block.

    Reads both the camelCase keys the dashboard writes and the
    snake_case keys a hand-written profile may use; anything
    missing or mistyped degrades to the empty default instead of
    breaking the project view.
    """
    block = approval if isinstance(approval, Mapping) else {}
    channel = block.get("channel")
    mode = block.get("mode")
    max_revisions = block.get("maxRevisions", block.get("max_revisions"))
    on_exhausted = block.get("onExhausted", block.get("on_exhausted"))
    policy_version = block.get("policyVersion", block.get("policy_version"))
    valid_revisions = (
        max_revisions
        if isinstance(max_revisions, int) and not isinstance(max_revisions, bool)
        else None
    )
    valid_version = (
        policy_version
        if isinstance(policy_version, int) and not isinstance(policy_version, bool)
        else None
    )
    view: dict[str, Any] = {
        "approvalChannel": channel if isinstance(channel, str) else "",
        "approvalMode": mode if isinstance(mode, str) else "",
        "approvalMaxRevisions": valid_revisions,
        "approvalOnExhausted": on_exhausted if isinstance(on_exhausted, str) else "",
    }
    if valid_version is not None:
        view["approvalPolicyVersion"] = valid_version
    return view


_LEGACY_POLICY_VERSION = 1


def _has_policy_version(mapping: Mapping[str, Any]) -> bool:
    return "policyVersion" in mapping or "policy_version" in mapping


def _policy_version_value(mapping: Mapping[str, Any]) -> int | None:
    raw = (
        mapping.get("policyVersion")
        if "policyVersion" in mapping
        else mapping.get("policy_version")
    )
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return None


def _version_key_for(mapping: Mapping[str, Any]) -> str:
    if "policy_version" in mapping or "per_stage" in mapping or "on_exhausted" in mapping:
        return "policy_version"
    return "policyVersion"


def _pin_legacy_ai_stages(
    updated_stages: dict[str, Any], prev_stage_map: Mapping[str, Any]
) -> None:
    for sid, p_cfg in prev_stage_map.items():
        if not isinstance(p_cfg, Mapping):
            continue
        if p_cfg.get("mode") != "ai" or _has_policy_version(p_cfg):
            continue
        if sid not in updated_stages:
            updated_stages[sid] = {
                **dict(p_cfg),
                _version_key_for(p_cfg): _LEGACY_POLICY_VERSION,
            }
            continue
        current = updated_stages[sid]
        if (
            isinstance(current, Mapping)
            and current.get("mode") == "ai"
            and not _has_policy_version(current)
        ):
            updated_stages[sid] = {
                **dict(current),
                _version_key_for(current): _LEGACY_POLICY_VERSION,
            }


def _upgrade_changed_stages(
    updated_stages: dict[str, Any],
    prev_stage_map: Mapping[str, Any] | None,
    *,
    is_new: bool,
) -> None:
    for sid, s_cfg in list(updated_stages.items()):
        if not isinstance(s_cfg, Mapping) or _has_policy_version(s_cfg):
            continue
        prev_cfg = prev_stage_map.get(sid) if isinstance(prev_stage_map, Mapping) else None
        prev_mode = prev_cfg.get("mode") if isinstance(prev_cfg, Mapping) else None
        if s_cfg.get("mode") == "ai" and (is_new or prev_mode != "ai"):
            updated_stages[sid] = {
                **dict(s_cfg),
                _version_key_for(s_cfg): APPROVAL_POLICY_VERSION,
            }


def _stamp_per_stage(
    approval: dict[str, Any],
    prev_approval: Mapping[str, Any] | None,
    *,
    is_new: bool,
    global_upgraded: bool,
) -> None:
    use_snake = "per_stage" in approval or (
        isinstance(prev_approval, Mapping) and "per_stage" in prev_approval
    )
    per_stage_key = "per_stage" if use_snake else "perStage"
    raw_stage = approval.get(per_stage_key)
    prev_stage_map = (
        (prev_approval.get("perStage") or prev_approval.get("per_stage"))
        if isinstance(prev_approval, Mapping)
        else None
    )
    updated_stages: dict[str, Any] = dict(raw_stage) if isinstance(raw_stage, Mapping) else {}
    if global_upgraded and isinstance(prev_stage_map, Mapping):
        _pin_legacy_ai_stages(updated_stages, prev_stage_map)
    _upgrade_changed_stages(updated_stages, prev_stage_map, is_new=is_new)
    if updated_stages:
        approval[per_stage_key] = updated_stages


def _previous_approval(previous_profile: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    if not isinstance(previous_profile, Mapping):
        return None
    prev_cfg = previous_profile.get("configuration")
    if not isinstance(prev_cfg, Mapping):
        return None
    prev_approval = prev_cfg.get("approval")
    return prev_approval if isinstance(prev_approval, Mapping) else None


def _apply_global_policy_version(updated: dict[str, Any], prev_mode: Any, *, is_new: bool) -> bool:
    if updated.get("mode") != "ai" or (not is_new and prev_mode == "ai"):
        return False
    if not _has_policy_version(updated):
        updated[_version_key_for(updated)] = APPROVAL_POLICY_VERSION
    version = _policy_version_value(updated)
    return version is not None and version >= APPROVAL_POLICY_VERSION


def stamp_autonomous_policy_version(
    payload: dict[str, Any],
    previous_profile: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Stamp policyVersion=2 independently per scope on newly autonomous policies."""
    config = payload.get("configuration")
    if not isinstance(config, Mapping):
        return payload
    approval = config.get("approval")
    if not isinstance(approval, Mapping):
        return payload
    prev_approval = _previous_approval(previous_profile)
    prev_mode = prev_approval.get("mode") if prev_approval is not None else None
    is_new = previous_profile is None
    updated = dict(approval)
    global_became_v2_ai = _apply_global_policy_version(updated, prev_mode, is_new=is_new)
    _stamp_per_stage(updated, prev_approval, is_new=is_new, global_upgraded=global_became_v2_ai)
    return {**payload, "configuration": {**dict(config), "approval": updated}}


@dataclass(frozen=True)
class DecisionRecord:
    """One approval decision to forward to the metrics sink."""

    project_id: str
    task_id: str | None
    agent_id: str | None
    decision: str
    reviewer_kind: str = "HUMAN"


def record_decision(metrics: Any, item: DecisionRecord) -> None:
    """Forward one approval decision to the metrics sink, if it takes them.

    Older sinks without the ``reviewer_kind`` parameter are retried
    without it; a failing sink never breaks the decision itself.
    """
    if not item.agent_id:
        return
    if metrics is None or not hasattr(metrics, "record_approval_decision"):
        return
    _call_sink(metrics.record_approval_decision, item)


def _call_sink(record: Any, item: DecisionRecord) -> None:
    try:
        record(
            ApprovalDecisionRecord(
                project_id=item.project_id,
                task_id=item.task_id,
                agent_id=item.agent_id or "",
                decision=item.decision,
                reviewer_kind=item.reviewer_kind,
            )
        )
    except TypeError:
        _call_sink_kwargs(record, item)
    except Exception:
        logger.exception("Approval metrics sink failed; decision itself already applied")


def _call_sink_kwargs(record: Any, item: DecisionRecord) -> None:
    """Fallback for sinks that still take the decision as keywords."""
    try:
        record(
            project_id=item.project_id,
            task_id=item.task_id,
            agent_id=item.agent_id,
            decision=item.decision,
            reviewer_kind=item.reviewer_kind,
            at=None,
        )
    except TypeError:
        with suppress(Exception):
            record(
                project_id=item.project_id,
                task_id=item.task_id,
                agent_id=item.agent_id,
                decision=item.decision,
            )
    except Exception:
        logger.exception("Approval metrics sink failed; decision itself already applied")


def bake_approval_context(
    context: Mapping[str, Any] | None, profiles: Mapping[str, Any], project_id: str
) -> dict[str, Any]:
    """A copy of the run context with the project's approval baked in."""
    merged = dict(context or {})
    approval_context = approval_context_for(profiles, project_id)
    if approval_context is not None:
        merged["approval"] = merge_approval_context(merged.get("approval"), approval_context)
    return merged


def approval_context_for(profiles: Mapping[str, Any], project_id: str) -> dict[str, Any] | None:
    """The approval context a new run of this project starts with.

    Invalid Phase 12 keys fail the run start loudly (ConfigError);
    a project without an approval block gets no context and the
    workflow's own step settings apply.
    """
    profile = profiles.get(project_id) or {}
    configuration = profile.get("configuration")
    approval = configuration.get("approval") if isinstance(configuration, Mapping) else None
    if not isinstance(approval, Mapping):
        return None
    parse_approval_overrides(approval)
    context: dict[str, Any] = {"overrides": deepcopy(dict(approval))}
    if "reviewers" in approval:
        policy = approval_policy_from_project(ProjectProfile.model_validate(profile))
        context["policy"] = {
            "reviewers": list(policy.reviewers),
            "minApprovals": policy.min_approvals,
            "expiresInSeconds": policy.expires_in_seconds,
        }
    return context


def merge_approval_context(caller: Any, approval_context: Mapping[str, Any]) -> dict[str, Any]:
    """Merge the profile's approval context over the caller's.

    The profile wins each key it sets; inside ``overrides`` the
    merge is per key, so caller keys the profile does not mention
    (e.g. a mode pin next to the profile's channel) survive instead
    of being clobbered wholesale.
    """
    merged = dict(caller) if isinstance(caller, Mapping) else {}
    caller_overrides = merged.get("overrides")
    merged.update(approval_context)
    profile_overrides = approval_context.get("overrides")
    if isinstance(caller_overrides, Mapping) and isinstance(profile_overrides, Mapping):
        combined = dict(caller_overrides)
        combined.update(profile_overrides)
        merged["overrides"] = combined
    return merged
