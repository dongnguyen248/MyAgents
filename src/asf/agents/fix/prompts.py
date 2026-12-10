from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from asf.agents._shared.codegen import FixContext
from asf.agents._shared.harness import (
    HarnessComponents,
    agent_skills_section,
    assemble_base_prompt,
    guardrails_memory_section,
)
from asf.agents._shared.rules import rules_section
from asf.agents._shared.skills import skills_section
from asf.contracts.models import AgentRequest, ModelMessage
from asf.tools.edit_blocks import BLOCKS_FORMAT_INSTRUCTIONS

FIX_EXTRA_INPUT: frozenset[str] = frozenset(
    {"previousFixError", "attemptHistory", "fixAttempt", "rollbackNote", "operatorGuidance"}
)


@dataclass(frozen=True)
class FixPrompts:
    system: str
    contract: str = ""
    tool_guidance: str = ""
    guardrails: str = ""
    memory: str = ""
    skills: Mapping[str, str] = field(default_factory=dict)

    def to_components(self) -> HarnessComponents:
        """The harness these loaded prompt files represent on their own."""
        return HarnessComponents(
            contract=self.contract,
            system=self.system,
            guardrails=self.guardrails,
            memory=self.memory,
            tool_guidance=self.tool_guidance,
            skills=self.skills,
        )


_RULES_INTRO = (
    "Project development rules — the standards this project's code"
    " must follow. Write the fix so the resulting code complies with"
    " them; where they conflict with the output contract above, the"
    " output contract wins:"
)


@dataclass(frozen=True)
class FixMessageOptions:
    edit_format: str = "blocks"
    harness: HarnessComponents | None = None


def build_fix_messages(
    prompts: FixPrompts,
    request: AgentRequest,
    context: FixContext,
    options: FixMessageOptions | None = None,
) -> list[ModelMessage]:
    opts = options if options is not None else FixMessageOptions()
    components = _components(prompts, opts.harness)
    payload = _payload(request, context, opts.edit_format, components.tool_guidance)
    return [
        ModelMessage(role="system", content=_system_message(prompts, request, opts.harness)),
        ModelMessage(role="user", content=json.dumps(payload, ensure_ascii=True)),
    ]


def _components(prompts: FixPrompts, harness: HarnessComponents | None) -> HarnessComponents:
    if harness is not None:
        return harness
    return prompts.to_components()


def _system_message(
    prompts: FixPrompts,
    request: AgentRequest,
    harness: HarnessComponents | None = None,
) -> str:
    components = _components(prompts, harness)
    system = assemble_base_prompt(components)
    project = request.context.get("project")
    if isinstance(project, str):
        project = json.loads(project)
    if isinstance(project, dict):
        skills = project.get("enabledSkills", [])
        if isinstance(skills, list) and all(isinstance(skill, str) for skill in skills):
            system += "\nEnabled skills: " + ", ".join(skills)
    system += rules_section(project, _RULES_INTRO, agent="fix")
    system += guardrails_memory_section(components)
    system += skills_section(project, "fix")
    system += agent_skills_section(components)
    return system


_ATTEMPT_ROOT_CAUSE = 2


def strategy_fields(request: AgentRequest) -> dict[str, Any]:
    raw = request.input.get("fixAttempt")
    attempt = raw if isinstance(raw, int) and raw >= 1 else 1
    return {
        "fix_attempt": attempt,
        "rollback_note": str(request.input.get("rollbackNote") or ""),
        "operator_guidance": str(request.input.get("operatorGuidance") or ""),
    }


def _strategy_instruction(attempt: int) -> str:
    self_check = (
        "Before emitting the patch, mentally verify each failing test: "
        "state how your patch resolves it and check for any risk of breaking passing tests."
    )
    if attempt <= 1:
        return f"Attempt 1: Fix directly from the failing error and errorContext. {self_check}"
    if attempt == _ATTEMPT_ROOT_CAUSE:
        return (
            "Attempt 2: First diagnose the root cause and explain why Attempt 1 was insufficient "
            f"before writing the patch. Do not repeat Attempt 1's approach. {self_check}"
        )
    return (
        f"Attempt {attempt}: Change approach — form at least 2 distinct alternative hypotheses "
        "not tried in attemptHistory, pick an untried hypothesis, and inspect related files in "
        f"repoMap. Do not repeat failed approaches. {self_check}"
    )


def _attach_optional_context(payload: dict[str, Any], context: FixContext) -> None:
    if context.rollback_note:
        payload["rollbackWarning"] = context.rollback_note
    if context.previous_error:
        payload["previousAttemptError"] = context.previous_error
    if context.attempt_history:
        payload["attemptHistory"] = list(context.attempt_history)
    if context.error_windows:
        payload["errorContext"] = {
            "label": "Error context (read-only, numbered)",
            "windows": dict(context.error_windows),
        }
    if context.repo_map:
        payload["repoMap"] = context.repo_map


def _payload(
    request: AgentRequest,
    context: FixContext,
    edit_format: str,
    tool_guidance: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if context.operator_guidance:
        payload["operatorGuidance"] = context.operator_guidance
    payload["taskItemId"] = context.task_id
    payload["baseRef"] = request.input["ref"]
    payload["expectedFiles"] = context.expected_files
    payload["baseFiles"] = context.existing_files
    payload["artifacts"] = [artifact.to_contract() for artifact in request.artifacts]
    payload["fixStrategy"] = _strategy_instruction(context.fix_attempt)
    _attach_optional_context(payload, context)
    payload["outputFormat"] = edit_format
    if edit_format == "blocks":
        payload["formatInstructions"] = BLOCKS_FORMAT_INSTRUCTIONS + tool_guidance
    return payload


def compute_fix_prompt_metrics(
    payload: dict[str, Any],
    *,
    raw_history_chars: int = 0,
    compacted_rounds: int = 0,
) -> dict[str, int]:
    """Compute counts-only prompt size metrics before and after compaction."""
    prompt_chars = len(json.dumps(payload, ensure_ascii=True))
    history_chars = (
        len(json.dumps(payload["attemptHistory"], ensure_ascii=True))
        if "attemptHistory" in payload
        else 0
    )
    uncompacted_chars = prompt_chars + max(0, raw_history_chars - history_chars)
    return {
        "fix_prompt_chars": prompt_chars,
        "fix_prompt_chars_uncompacted": uncompacted_chars,
        "fix_history_chars": history_chars,
        "fix_history_compacted_rounds": compacted_rounds,
    }
