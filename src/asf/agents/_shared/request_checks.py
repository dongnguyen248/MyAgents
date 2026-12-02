"""Request validators shared by the agents.

Each agent's ``_check`` is a composition of small validators that
each return ``list[Issue]`` for one concern. The validators whose
logic is identical across agents live here; the message text is
passed in where agents word the same failure differently, so no
agent's observable validation output changes. (The sibling
``validation`` module holds the pydantic field validators.)
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from asf.agents.base import Issue
from asf.common.constants.limits import MAX_TASK_INPUT_CHARS
from asf.common.constants.llm import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    effective_input_limit_chars,
)
from asf.contracts.models import AgentRequest, Artifact

TASK_ITEM_ID_PATTERN = re.compile(r"T[1-9][0-9]*")
POSITIVE_VERSION_PATTERN = re.compile(r"[1-9][0-9]*")


def is_task_item_id(value: Any) -> bool:
    return isinstance(value, str) and TASK_ITEM_ID_PATTERN.fullmatch(value) is not None


def is_positive_version(value: Any) -> bool:
    return isinstance(value, str) and POSITIVE_VERSION_PATTERN.fullmatch(value) is not None


def artifacts_of(request: AgentRequest, kind: str) -> list[Artifact]:
    return [artifact for artifact in request.artifacts if artifact.type == kind]


def artifact_has_text(artifact: Artifact) -> bool:
    if not isinstance(artifact.content, dict):
        return False
    text = artifact.content.get("text")
    return isinstance(text, str) and bool(text.strip())


def check_agent_id(request: AgentRequest, expected_id: str, message: str) -> list[Issue]:
    if request.agent_id == expected_id:
        return []
    return [Issue("agentId", message)]


def check_attempt(request: AgentRequest) -> list[Issue]:
    attempt = request.metadata.get("attempt", 1)
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        return [Issue("metadata.attempt", "metadata.attempt must be an integer >= 1")]
    return []


def check_task_item_id(request: AgentRequest) -> list[Issue]:
    value = request.input.get("taskItemId")
    if not value:
        return [Issue("input.taskItemId", "input.taskItemId is required")]
    if not isinstance(value, str):
        return [Issue("input.taskItemId", "input.taskItemId must be a string")]
    if not is_task_item_id(value):
        message = f"input.taskItemId '{value}' must match '^T[1-9][0-9]*$'"
        return [Issue("input.taskItemId", message)]
    return []


def check_ref(request: AgentRequest) -> list[Issue]:
    ref = request.input.get("ref")
    if not ref:
        return [Issue("input.ref", "input.ref is required")]
    if not isinstance(ref, str) or not ref.strip():
        return [Issue("input.ref", "input.ref must be a non-empty string")]
    return []


def check_language(request: AgentRequest, message: str) -> list[Issue]:
    if "language" not in request.input:
        return []
    language = request.input["language"]
    if not isinstance(language, str) or not language.strip():
        return [Issue("input.language", message)]
    return []


def check_input_keys(request: AgentRequest, allowed: set[str], message: str) -> list[Issue]:
    if set(request.input) - allowed:
        return [Issue("input", message)]
    return []


def check_no_feedback(request: AgentRequest, message: str) -> list[Issue]:
    if request.feedback:
        return [Issue("feedback", message)]
    return []


def check_required_artifact(request: AgentRequest, kind: str) -> list[Issue]:
    arts = artifacts_of(request, kind)
    if len(arts) != 1:
        return [Issue("artifacts", f"Exactly one artifact of type {kind} is required")]
    index = request.artifacts.index(arts[0])
    return [
        *_artifact_text_issue(request, index, kind),
        *_artifact_version_issue(request, index, kind),
    ]


def check_revision_artifact(request: AgentRequest, kind: str, feedback_message: str) -> list[Issue]:
    arts = artifacts_of(request, kind)
    if len(arts) > 1:
        return [Issue("artifacts", f"At most one artifact of type {kind} is permitted")]
    if not arts:
        return []
    index = request.artifacts.index(arts[0])
    issues: list[Issue] = []
    if not request.feedback:
        issues.append(Issue("feedback", feedback_message))
    issues.extend(_artifact_text_issue(request, index, kind))
    issues.extend(_artifact_version_issue(request, index, kind))
    return issues


def _artifact_text_issue(request: AgentRequest, index: int, kind: str) -> list[Issue]:
    if artifact_has_text(request.artifacts[index]):
        return []
    message = f"{kind} artifact must have inline content mapping with non-empty 'text'"
    return [Issue(f"artifacts[{index}].content.text", message)]


def _artifact_version_issue(request: AgentRequest, index: int, kind: str) -> list[Issue]:
    version = request.artifacts[index].version
    if is_positive_version(version):
        return []
    message = f"{kind} artifact version '{version}' must match '^[1-9][0-9]*$'"
    return [Issue(f"artifacts[{index}].version", message)]


def check_orphan_feedback(request: AgentRequest, kind: str) -> list[Issue]:
    if request.feedback and not artifacts_of(request, kind):
        message = f"feedback provided without a previous {kind} artifact to revise"
        return [Issue("artifacts", message)]
    return []


def check_artifact_types(request: AgentRequest, allowed: set[str]) -> list[Issue]:
    issues: list[Issue] = []
    for index, artifact in enumerate(request.artifacts):
        if artifact.type not in allowed:
            message = f"Unknown artifact type '{artifact.type}'; allowed: {sorted(allowed)}"
            issues.append(Issue(f"artifacts[{index}].type", message))
    return issues


def agent_input_limit(hard_cap: int, model: str | None, parameters: Mapping[str, Any]) -> int:
    raw_max = parameters.get("max_tokens")
    max_out = (
        raw_max
        if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max > 0
        else DEFAULT_MAX_OUTPUT_TOKENS
    )
    return effective_input_limit_chars(hard_cap, model, max_out)


def task_size_check(
    request: AgentRequest, model: str | None, parameters: Mapping[str, Any]
) -> list[Issue]:
    limit = agent_input_limit(MAX_TASK_INPUT_CHARS, model, parameters)
    msg = f"Combined SPEC+PLAN content is {{total}} characters, exceeds limit {limit}"
    return check_text_size(request, {"SPEC", "PLAN"}, limit, msg)


def check_text_size(
    request: AgentRequest, kinds: set[str], limit: int, message: str
) -> list[Issue]:
    total = 0
    for artifact in request.artifacts:
        if artifact.type not in kinds:
            continue
        if isinstance(artifact.content, dict) and isinstance(artifact.content.get("text"), str):
            total += len(artifact.content["text"])
    if total > limit:
        formatted = message.format(total=total, limit=limit) if "{total}" in message else message
        return [Issue("artifacts", formatted)]
    return []
