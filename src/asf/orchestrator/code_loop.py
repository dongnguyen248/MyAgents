from __future__ import annotations

from pydantic import Field

from asf.agents._shared.code_agents import task_items
from asf.agents.task.agent import MAX_TASKS, TaskContent
from asf.configuration.platform import ConfigModel, RetryPolicySettings
from asf.contracts.models import Artifact
from asf.state_machine.graph import Edge, StageGraph, StageInfo
from asf.state_machine.triggers import StageKind, Trigger
from asf.workflow.definition import WorkflowDefinition, WorkflowStepDef

FIX_STEP = "__code_fix"
FIX_STAGE = "CODE_FIX"
REWORK_STAGE = "CODE_REWORK"
ESCALATED_STAGE = "CODE_FIX_ESCALATED"
TEST_ESCALATED_STAGE = "TEST_ESCALATED"


class CodeLoopPolicy(ConfigModel):
    max_fixes: int = Field(default=3, ge=0, le=100)
    hard_cap_fixes: int = Field(default=6, ge=0, le=100)
    stalled_stop_after: int = Field(default=2, ge=1, le=20)
    rollback_on_regression: bool = True
    flaky_retest_count: int = Field(default=1, ge=0, le=5)
    triage_llm_enabled: bool = False
    triage_llm_on_first_stall: bool = True
    escalate_model_tier_from_attempt: int | None = Field(default=3, ge=1, le=20)
    all_task_items: bool = True
    fix_retry_policy: RetryPolicySettings | None = None


def fix_attempts_of(context: dict[str, object]) -> list[dict[str, object]]:
    """Return stored _fixAttempts entries, or [] for legacy runs without the key."""
    raw = context.get("_fixAttempts")
    if not isinstance(raw, list):
        return []
    return [dict(entry) for entry in raw if isinstance(entry, dict)]


def _find_code_step(
    definition: WorkflowDefinition, kind: str, *, required: bool
) -> WorkflowStepDef | None:
    matches = [step for step in definition.steps if step.agent_type == kind]
    if not matches and not required:
        return None
    if len(matches) != 1 or matches[0].requires_approval or matches[0].action is not None:
        raise ValueError("Code loops require one plain implement, review and test agent step")
    return matches[0]


def _validate_code_order(
    definition: WorkflowDefinition, result: dict[str, WorkflowStepDef]
) -> None:
    impl_idx = definition.steps.index(result["implement"])
    test_idx = definition.steps.index(result["test"])
    review_step = result.get("review")
    if review_step is None:
        valid = test_idx == impl_idx + 1
    else:
        review_idx = definition.steps.index(review_step)
        valid = (impl_idx, review_idx, test_idx) == (impl_idx, impl_idx + 1, impl_idx + 2) or (
            impl_idx,
            test_idx,
            review_idx,
        ) == (impl_idx, impl_idx + 1, impl_idx + 2)
    if not valid:
        raise ValueError("Implement, review and test must be consecutive and ordered")


def code_steps(definition: WorkflowDefinition) -> dict[str, WorkflowStepDef]:
    result: dict[str, WorkflowStepDef] = {}
    for kind, required in (("implement", True), ("review", False), ("test", True)):
        step = _find_code_step(definition, kind, required=required)
        if step is not None:
            result[kind] = step
    _validate_code_order(definition, result)
    expected = {"implement": ["CODE"], "review": ["CODE_REVIEW"], "test": ["TEST_REPORT"]}
    for kind, step in result.items():
        if step.produces != expected[kind]:
            raise ValueError("Code loop artifact outputs do not match the agent contracts")
    return result


_LOOP_STAGES = (FIX_STAGE, REWORK_STAGE, ESCALATED_STAGE, TEST_ESCALATED_STAGE)


def _plain_step_escalations(
    graph: StageGraph,
    definition: WorkflowDefinition,
    steps: dict[str, WorkflowStepDef],
) -> tuple[list[StageInfo], list[Edge]]:
    existing = {s.name for s in graph.stages} | set(_LOOP_STAGES)
    extra_stages: list[StageInfo] = []
    extra_edges: list[Edge] = []
    for step in definition.steps:
        if step.requires_approval or step.stage == steps["test"].stage:
            continue
        esc = f"{step.stage}_ESCALATED"
        if esc in existing:
            continue
        extra_stages.append(StageInfo(esc, StageKind.ESCALATED, step.id))
        extra_edges.extend(
            [
                Edge(step.stage, Trigger.ESCALATE, esc),
                Edge(esc, Trigger.RESUME, step.stage),
                Edge(esc, Trigger.FAIL, "FAILED"),
                Edge(esc, Trigger.CANCEL, "CANCELLED"),
                Edge(esc, Trigger.BLOCK, "BLOCKED"),
            ]
        )
    return extra_stages, extra_edges


def loop_graph(
    graph: StageGraph,
    definition: WorkflowDefinition,
    policy: CodeLoopPolicy,
) -> StageGraph:
    steps = code_steps(definition)
    if {stage.name for stage in graph.stages} & set(_LOOP_STAGES):
        raise ValueError("Workflow stages collide with code-loop stages")
    if any(step.id == FIX_STEP for step in definition.steps):
        raise ValueError("Workflow step ID collides with the code-loop step")
    extra_stages, extra_edges = _plain_step_escalations(graph, definition, steps)
    stages = (*graph.stages, *_loop_stages(steps), *extra_stages)
    edges = [*graph.edges, *_loop_edges(graph, definition, steps), *extra_edges]
    return StageGraph(stages, tuple(edges), {**graph.max_revisions, FIX_STEP: policy.max_fixes})


def _loop_stages(steps: dict[str, WorkflowStepDef]) -> tuple[StageInfo, ...]:
    return (
        StageInfo(FIX_STAGE, StageKind.STEP, FIX_STEP),
        StageInfo(REWORK_STAGE, StageKind.REJECTED, FIX_STEP),
        StageInfo(ESCALATED_STAGE, StageKind.ESCALATED, FIX_STEP),
        StageInfo(TEST_ESCALATED_STAGE, StageKind.ESCALATED, steps["test"].id),
    )


def _fix_complete_target(definition: WorkflowDefinition, steps: dict[str, WorkflowStepDef]) -> str:
    review_step = steps.get("review")
    if review_step is None:
        return steps["test"].stage
    review_idx = definition.steps.index(review_step)
    test_idx = definition.steps.index(steps["test"])
    return review_step.stage if review_idx < test_idx else steps["test"].stage


def _loop_edges(
    graph: StageGraph,
    definition: WorkflowDefinition,
    steps: dict[str, WorkflowStepDef],
) -> list[Edge]:
    edges = [
        Edge(steps["test"].stage, Trigger.REQUEST_CHANGES, REWORK_STAGE),
        Edge(REWORK_STAGE, Trigger.REVISE, FIX_STAGE, "within_limit"),
        Edge(REWORK_STAGE, Trigger.REVISE, ESCALATED_STAGE, "limit_reached"),
        Edge(FIX_STAGE, Trigger.ESCALATE, ESCALATED_STAGE),
        Edge(REWORK_STAGE, Trigger.ESCALATE, ESCALATED_STAGE),
        Edge(ESCALATED_STAGE, Trigger.RESUME, FIX_STAGE),
        Edge(FIX_STAGE, Trigger.COMPLETE, _fix_complete_target(definition, steps)),
        Edge(steps["test"].stage, Trigger.ADVANCE, steps["implement"].stage),
        *_test_escalation_edges(graph, steps),
    ]
    if "review" in steps:
        edges.insert(0, Edge(steps["review"].stage, Trigger.REQUEST_CHANGES, REWORK_STAGE))
    for stage in _LOOP_STAGES:
        edges.extend(
            [
                Edge(stage, Trigger.FAIL, "FAILED"),
                Edge(stage, Trigger.CANCEL, "CANCELLED"),
            ]
        )
    return edges


def _test_escalation_edges(graph: StageGraph, steps: dict[str, WorkflowStepDef]) -> list[Edge]:
    """The NO_TESTS operator stop, hung off the test stage.

    ESCALATE parks the run at TEST_ESCALATED; RESUME returns for a
    retest with replaced commands; COMPLETE leaves by the test
    stage's own exit (the skip path), and ADVANCE serves the
    multi-item skip through the same bookkeeping a pass uses.
    """
    test_stage = steps["test"].stage
    after_test = next(
        (
            edge.target
            for edge in graph.edges
            if edge.source == test_stage and edge.trigger == Trigger.COMPLETE
        ),
        "COMPLETED",
    )
    return [
        Edge(test_stage, Trigger.ESCALATE, TEST_ESCALATED_STAGE),
        Edge(ESCALATED_STAGE, Trigger.ADVANCE, test_stage),
        Edge(TEST_ESCALATED_STAGE, Trigger.RESUME, test_stage),
        Edge(TEST_ESCALATED_STAGE, Trigger.COMPLETE, after_test),
        Edge(TEST_ESCALATED_STAGE, Trigger.ADVANCE, steps["implement"].stage),
    ]


def ordered_task_ids(artifact: Artifact) -> list[str]:
    items = task_items(artifact)
    tasks = TaskContent.model_validate({"tasks": items}).tasks
    if len(tasks) > MAX_TASKS:
        raise ValueError("TASK exceeds the task count limit")
    by_id = {task.id: task for task in tasks}
    if len(by_id) != len(tasks):
        raise ValueError("TASK IDs must be unique")
    if any(set(task.depends_on) - by_id.keys() for task in tasks):
        raise ValueError("TASK has unknown dependencies")
    ordered: list[str] = []
    while len(ordered) < len(tasks):
        ready = [
            task.id
            for task in tasks
            if task.id not in ordered and set(task.depends_on) <= set(ordered)
        ]
        if not ready:
            raise ValueError("TASK dependencies contain a cycle")
        ordered.extend(ready)
    return ordered
