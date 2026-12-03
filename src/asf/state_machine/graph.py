from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from asf.state_machine.triggers import StageKind, Trigger
from asf.workflow.definition import (
    DEFAULT_MAX_REVISIONS,
    WorkflowDefinition,
    WorkflowStepDef,
)

Guard = Literal["none", "within_limit", "limit_reached"]

_GATED_STAGE_KINDS = (
    ("DRAFT", StageKind.DRAFT),
    ("REVIEW", StageKind.REVIEW),
    ("REJECTED", StageKind.REJECTED),
    ("APPROVED", StageKind.APPROVED),
    ("ESCALATED", StageKind.ESCALATED),
)


@dataclass(frozen=True)
class StageInfo:
    name: str
    kind: StageKind
    step_id: str | None = None


@dataclass(frozen=True)
class Edge:
    source: str
    trigger: Trigger
    target: str
    guard: Guard = "none"


@dataclass(frozen=True)
class StageGraph:
    stages: tuple[StageInfo, ...]
    edges: tuple[Edge, ...]
    max_revisions: Mapping[str, int]


def _entry_stage_name(step: WorkflowStepDef) -> str:
    if step.requires_approval:
        return f"{step.stage}_DRAFT"
    return step.stage


def _add_gated_edges(edges: list[Edge], step: WorkflowStepDef, next_target: str) -> None:
    s_name = step.stage
    draft = f"{s_name}_DRAFT"
    review = f"{s_name}_REVIEW"
    rejected = f"{s_name}_REJECTED"
    approved = f"{s_name}_APPROVED"
    escalated = f"{s_name}_ESCALATED"
    edges.extend(
        (
            Edge(source=draft, trigger=Trigger.COMPLETE, target=review),
            Edge(source=review, trigger=Trigger.APPROVED, target=approved),
            Edge(source=review, trigger=Trigger.REJECTED, target=rejected),
            Edge(source=review, trigger=Trigger.REQUEST_CHANGES, target=rejected),
            Edge(source=rejected, trigger=Trigger.REVISE, target=draft, guard="within_limit"),
            Edge(
                source=rejected,
                trigger=Trigger.REVISE,
                target=escalated,
                guard="limit_reached",
            ),
            Edge(source=draft, trigger=Trigger.ESCALATE, target=escalated),
            Edge(source=escalated, trigger=Trigger.RESUME, target=draft),
            Edge(source=escalated, trigger=Trigger.APPROVED, target=approved),
            Edge(source=approved, trigger=Trigger.ADVANCE, target=next_target),
        )
    )


def build_graph(definition: WorkflowDefinition) -> StageGraph:
    stages: list[StageInfo] = [StageInfo(name="NEW", kind=StageKind.INITIAL, step_id=None)]
    max_revisions: dict[str, int] = {}

    for step in definition.steps:
        if step.requires_approval:
            s_name = step.stage
            for suffix, kind in _GATED_STAGE_KINDS:
                stages.append(StageInfo(name=f"{s_name}_{suffix}", kind=kind, step_id=step.id))
            max_revisions[step.id] = (
                step.max_revisions if step.max_revisions is not None else DEFAULT_MAX_REVISIONS
            )
        else:
            stages.append(StageInfo(name=step.stage, kind=StageKind.STEP, step_id=step.id))

    _add_terminal_stages(stages)

    edges: list[Edge] = []
    steps = definition.steps

    # 1. NEW --START--> entry(first step)
    edges.append(Edge(source="NEW", trigger=Trigger.START, target=_entry_stage_name(steps[0])))

    # 2. Step transitions
    num_steps = len(steps)
    for i, step in enumerate(steps):
        next_target = _entry_stage_name(steps[i + 1]) if i + 1 < num_steps else "COMPLETED"
        if step.requires_approval:
            _add_gated_edges(edges, step, next_target)
        else:
            # plain step: S --COMPLETE--> entry(next step)
            edges.append(Edge(source=step.stage, trigger=Trigger.COMPLETE, target=next_target))

    # 3. Every non-terminal stage --FAIL--> FAILED, --CANCEL--> CANCELLED, --BLOCK--> BLOCKED
    terminal_stages = {
        "COMPLETED",
        "COMPLETED_WITH_WARNINGS",
        "FAILED",
        "CANCELLED",
        "BLOCKED",
    }
    for stage_info in stages:
        if stage_info.name not in terminal_stages:
            edges.append(Edge(source=stage_info.name, trigger=Trigger.FAIL, target="FAILED"))
            edges.append(Edge(source=stage_info.name, trigger=Trigger.CANCEL, target="CANCELLED"))
            edges.append(Edge(source=stage_info.name, trigger=Trigger.BLOCK, target="BLOCKED"))
            edges.append(
                Edge(
                    source=stage_info.name,
                    trigger=Trigger.COMPLETE_WITH_WARNINGS,
                    target="COMPLETED_WITH_WARNINGS",
                )
            )

    return StageGraph(
        stages=tuple(stages),
        edges=tuple(edges),
        max_revisions=max_revisions,
    )


def _add_terminal_stages(stages: list[StageInfo]) -> None:
    for name, kind in (
        ("COMPLETED", StageKind.COMPLETED),
        ("COMPLETED_WITH_WARNINGS", StageKind.COMPLETED_WITH_WARNINGS),
        ("FAILED", StageKind.FAILED),
        ("CANCELLED", StageKind.CANCELLED),
        ("BLOCKED", StageKind.BLOCKED),
    ):
        stages.append(StageInfo(name=name, kind=kind, step_id=None))
