from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from asf.agents._shared.design_prompts import (
    DesignSystemOptions,
    build_design_messages,
    build_design_system_content,
    build_design_user_content,
    format_language_section,
)
from asf.agents._shared.harness import (
    HarnessComponents,
)
from asf.agents._shared.prompt_context import (
    linked_artifact_section,
    project_context_section,
    revision_sections,
)
from asf.agents._shared.rules import detect_task_stack
from asf.agents.plan.milestones import (
    MAX_MILESTONES,
    MilestoneValidationError,
    milestone_ancestors,
    parse_milestones,
)
from asf.contracts.models import ApprovalFeedback, ModelMessage

__all__ = [
    "TaskPromptContext",
    "TaskPrompts",
    "TaskTemplate",
    "build_task_messages",
    "build_user_message",
    "format_milestone_dependency_rules",
    "validate_task_output",
    "parse_milestones",
    "milestone_ancestors",
    "MAX_MILESTONES",
]

_RULES_INTRO = (
    "Project development rules — the standards this project's code"
    " must follow. Break the work into tasks that comply with them,"
    " including any tasks the standards require (for example"
    " dedicated constants files, DTOs, or tests); where they"
    " conflict with the output contract above, the output contract"
    " wins:"
)


@dataclass(frozen=True)
class TaskPrompts:
    system: str
    revision: str
    contract: str = ""
    guardrails: str = ""
    memory: str = ""
    skills: Mapping[str, str] = field(default_factory=dict)

    def to_components(self) -> HarnessComponents:
        """The harness these loaded prompt files represent on their own."""
        return HarnessComponents(
            contract=self.contract,
            system=self.system,
            revision=self.revision,
            guardrails=self.guardrails,
            memory=self.memory,
            skills=self.skills,
        )


@dataclass(frozen=True)
class TaskTemplate:
    text: str

    @classmethod
    def from_text(cls, text: str) -> TaskTemplate:
        return cls(text=text)


@dataclass(frozen=True)
class TaskPromptContext:
    prompts: TaskPrompts
    template: TaskTemplate
    spec_artifact: dict[str, Any]
    plan_artifact: dict[str, Any]
    language: str | None
    project_context: dict[str, Any] | None
    previous_task: tuple[str, str] | None = None
    feedback: Sequence[ApprovalFeedback] = ()
    harness: HarnessComponents | None = None
    repo_listing: str | None = None


def validate_task_output(task_text: str) -> list[str]:
    """Validates task JSON output structure.

    Returns a list of issue strings (empty if valid).
    """
    issues: list[str] = []

    try:
        data = json.loads(task_text)
    except json.JSONDecodeError as e:
        issues.append(f"Invalid JSON: {e}")
        return issues

    if not isinstance(data, dict):
        issues.append("Task output must be a JSON object")
        return issues

    if "tasks" not in data:
        issues.append("Missing 'tasks' key in JSON envelope")
        return issues

    tasks = data["tasks"]
    if not isinstance(tasks, list):
        issues.append("'tasks' must be a list")
        return issues

    return issues


def format_milestone_dependency_rules(plan_artifact: Mapping[str, Any] | None) -> str:
    """Format allowed ancestor milestones per PLAN milestone for prompt & repair guidance."""
    try:
        milestones = parse_milestones(_artifact_text(plan_artifact))
    except MilestoneValidationError:
        return ""
    if not milestones:
        return ""
    ancestors = milestone_ancestors(milestones)
    lines = [
        "## Milestone Dependency Graph (from PLAN)",
        "Every milestone listed below MUST have >= 1 task assigned.",
        (
            "Cross-milestone `dependsOn` is ONLY allowed to tasks in the same milestone "
            "or in that milestone's listed ancestor milestones. Never drop a meaningful "
            "dependency just to pass validation; if a task requires a deliverable from a "
            "non-ancestor milestone, report the missing PLAN milestone dependency clearly."
        ),
    ]
    for m in milestones:
        allowed = sorted(ancestors.get(m.id, frozenset()) | {m.id}, key=lambda x: int(x[1:]))
        direct = ", ".join(m.depends_on) if m.depends_on else "none"
        lines.append(
            f"- {m.id} (direct dependsOn: {direct}): "
            f"allowed task dependsOn milestones = [{', '.join(allowed)}]"
        )
    return "\n".join(lines)


def _milestone_sections(plan_artifact: Mapping[str, Any] | None) -> list[str]:
    rules = format_milestone_dependency_rules(plan_artifact)
    return [rules] if rules else []


def build_user_message(context: TaskPromptContext) -> str:
    """Builds the user prompt message with fixed sections."""
    tech = (context.project_context or {}).get("technology")
    spec_text = _artifact_text(context.spec_artifact)
    plan_text = _artifact_text(context.plan_artifact)
    stack = detect_task_stack(context.language, tech, text_signal=f"{spec_text}\n{plan_text}")
    sections = [
        linked_artifact_section(context.spec_artifact, "Linked SPEC"),
        linked_artifact_section(context.plan_artifact, "Linked PLAN"),
        *_milestone_sections(context.plan_artifact),
        format_language_section(context.language),
        project_context_section(context.project_context, task_stack=stack),
        *_listing_sections(context.repo_listing),
        f"## Template\n{context.template.text}",
        *revision_sections(context.previous_task, "Previous task", context.feedback),
    ]
    return build_design_user_content(sections)


def _listing_sections(repo_listing: str | None) -> list[str]:
    if not repo_listing:
        return []
    return [f"## Repository files\n{repo_listing}"]


def _components(context: TaskPromptContext) -> HarnessComponents:
    if context.harness is not None:
        return context.harness
    return context.prompts.to_components()


def _artifact_text(artifact: Mapping[str, Any] | None) -> str:
    if not isinstance(artifact, dict):
        return ""
    content = artifact.get("content")
    if isinstance(content, dict):
        text = content.get("text")
        return text if isinstance(text, str) else ""
    return content if isinstance(content, str) else ""


def _system_content(context: TaskPromptContext) -> str:
    components = _components(context)
    tech = (context.project_context or {}).get("technology")
    spec_text = _artifact_text(context.spec_artifact)
    plan_text = _artifact_text(context.plan_artifact)
    stack = detect_task_stack(context.language, tech, text_signal=f"{spec_text}\n{plan_text}")
    opts = DesignSystemOptions(
        agent_type="task",
        rules_intro=_RULES_INTRO,
        task_stack=stack,
        is_revision=context.previous_task is not None,
    )
    return build_design_system_content(components, context.project_context, opts)


def build_task_messages(context: TaskPromptContext) -> list[ModelMessage]:
    """Constructs the system and user messages for TaskAgent."""
    return build_design_messages(_system_content(context), build_user_message(context))
