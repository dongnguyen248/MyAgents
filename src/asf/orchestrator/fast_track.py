"""Deterministic zero-LLM synthetic artifact seeding for quick workflow profiles."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from asf.common.constants.artifacts import ARTIFACT_PLAN, ARTIFACT_SPEC, ARTIFACT_TASK
from asf.common.constants.workflow import QUICK_PROFILES
from asf.contracts.models import Artifact

_SYNTHETIC_CREATOR = "orchestrator:fast-track"
_QUICK_STEP_ARTIFACTS: dict[str, tuple[str, ...]] = {
    "implement": (ARTIFACT_SPEC, ARTIFACT_PLAN, ARTIFACT_TASK),
    "review": (ARTIFACT_SPEC, ARTIFACT_PLAN, ARTIFACT_TASK),
    "fix": (ARTIFACT_SPEC, ARTIFACT_PLAN, ARTIFACT_TASK),
    "test": (ARTIFACT_TASK,),
}


@dataclass(frozen=True)
class SyntheticSeedInput:
    """Inputs for deterministic SPEC/PLAN/TASK synthesis."""

    task_id: str
    title: str | None
    requirement: str
    now: datetime
    new_id: Callable[[], str]


def is_quick_profile(context: Mapping[str, Any] | None) -> bool:
    """Return True when run context requests a quick workflow profile."""
    if not isinstance(context, Mapping):
        return False
    profile = context.get("workflowProfile")
    return isinstance(profile, str) and profile in QUICK_PROFILES


def _spec_artifact(artifact_id: str, title: str, req: str, now: datetime) -> Artifact:
    text = f"# {title}\n\n{req}\n"
    return Artifact(
        id=artifact_id,
        name=f"Synthetic Spec: {title}",
        type=ARTIFACT_SPEC,
        version="1",
        created_by=_SYNTHETIC_CREATOR,
        created_at=now,
        content={"text": text, "requirement": req, "synthetic": True},
        metadata={"synthetic": True, "fastTrack": True},
    )


def _plan_artifact(artifact_id: str, title: str, spec_id: str, now: datetime) -> Artifact:
    text = (
        f"# Plan: {title}\n\n## M1: Direct Implementation\n"
        "Implement the requested change directly and verify with automated tests.\n"
    )
    return Artifact(
        id=artifact_id,
        name=f"Synthetic Plan: {title}",
        type=ARTIFACT_PLAN,
        version="1",
        created_by=_SYNTHETIC_CREATOR,
        created_at=now,
        content={"text": text, "milestones": [{"id": "M1", "title": title}], "synthetic": True},
        metadata={"synthetic": True, "fastTrack": True, "specArtifactId": spec_id},
    )


def _synthetic_task_item(title: str, req: str) -> dict[str, Any]:
    return {
        "id": "T1",
        "title": title,
        "milestoneRef": "M1",
        "description": req,
        "acceptanceCriteria": [f"Implements: {title}", "Automated tests pass"],
        "dependsOn": [],
        "expectedFiles": [],
        "verificationHint": "Run configured project test commands",
    }


def _task_artifact(
    artifact_id: str,
    title_and_req: tuple[str, str],
    refs: tuple[str, str],
    now: datetime,
) -> Artifact:
    title, req = title_and_req
    spec_id, plan_id = refs
    item = _synthetic_task_item(title, req)
    text = f"# Tasks: {title}\n\n- **T1**: {title}\n"
    meta = {
        "synthetic": True,
        "fastTrack": True,
        "specArtifactId": spec_id,
        "planArtifactId": plan_id,
    }
    return Artifact(
        id=artifact_id,
        name=f"Synthetic Task: {title}",
        type=ARTIFACT_TASK,
        version="1",
        created_by=_SYNTHETIC_CREATOR,
        created_at=now,
        content={"text": text, "tasks": [item], "synthetic": True},
        metadata=meta,
    )


def seed_synthetic_artifacts(seed: SyntheticSeedInput) -> dict[str, Artifact]:
    """Build deterministic SPEC, PLAN, and single-item TASK artifacts (0 LLM calls)."""
    clean_title = (seed.title or "").strip() or seed.task_id
    clean_req = seed.requirement.strip() or clean_title
    spec_art = _spec_artifact(seed.new_id(), clean_title, clean_req, seed.now)
    plan_art = _plan_artifact(seed.new_id(), clean_title, spec_art.id, seed.now)
    task_art = _task_artifact(
        seed.new_id(),
        (clean_title, clean_req),
        (spec_art.id, plan_art.id),
        seed.now,
    )
    return {ARTIFACT_SPEC: spec_art, ARTIFACT_PLAN: plan_art, ARTIFACT_TASK: task_art}


def append_preseeded_types(
    agent_type: str | None,
    types: list[str],
    artifacts: Mapping[str, Artifact],
) -> list[str]:
    """Attach pre-seeded synthetic SPEC/PLAN/TASK artifacts needed by code agents."""
    needed = _QUICK_STEP_ARTIFACTS.get(agent_type or "", ())
    combined = [*needed, *types]
    return list(dict.fromkeys(kind for kind in combined if kind in artifacts))
