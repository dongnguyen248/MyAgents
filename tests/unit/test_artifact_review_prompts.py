from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from asf.agents.artifact_review.prompts import ReviewTarget, build_artifact_review_messages
from asf.agents.loading import (
    load_artifact_review_prompts,
    load_spec_prompts,
    load_spec_template,
)
from asf.agents.spec.prompts import SpecPromptContext, build_spec_messages
from asf.contracts.models import AgentRequest, ApprovalFeedback, Artifact

_NOW = datetime(2026, 3, 1, tzinfo=UTC)


def _sample_spec_artifact() -> Artifact:
    return Artifact(
        id="spec-1",
        type="SPEC",
        name="SPEC.md",
        version="1",
        content={"format": "markdown", "text": "## Background / Goal\nAdd helper.\n"},
        created_by="agent-spec",
        created_at=_NOW,
    )


def test_artifact_review_filters_code_rules_for_spec_and_plan() -> None:
    prompts = load_artifact_review_prompts()
    spec_art = _sample_spec_artifact()
    long_rules = (
        "<!-- stack: typescript -->\n# TypeScript Rules\n"
        "## Formatting\n"
        + ("Use single quotes and 2 spaces.\n" * 400)
        + "\n# Code Structure\n## Functions\nMax 30 lines per function.\n"
        + "\n# Security\n## Validation\nValidate untrusted input.\n"
    )
    project = {
        "name": "MyAgent",
        "technology": {"backend": ["python"]},
        "reviewRules": long_rules,
    }
    req = AgentRequest(
        request_id="req-1",
        workflow_id="wf",
        task_id="T1",
        project_id="myagent",
        agent_id="agent-artifact-review",
        artifacts=[spec_art],
        context={"project": project},
        input={"stage": "spec", "round": 1},
    )
    spec_msgs = build_artifact_review_messages(
        prompts=prompts,
        request=req,
        target=ReviewTarget(
            stage="spec", round_number=1, artifact=spec_art, upstream=(), previous=None
        ),
    )
    task_msgs = build_artifact_review_messages(
        prompts=prompts,
        request=req,
        target=ReviewTarget(
            stage="task", round_number=1, artifact=spec_art, upstream=(), previous=None
        ),
    )
    assert len(spec_msgs[0].content) < len(task_msgs[0].content)
    assert "Use single quotes" not in spec_msgs[0].content
    assert "Open questions" in spec_msgs[0].content
    assert "MINOR" in spec_msgs[0].content


def test_spec_prompts_include_proportional_and_minimal_revision_guidance() -> None:
    prompts = load_spec_prompts()
    template = load_spec_template(Path("templates"))
    init_msgs = build_spec_messages(
        SpecPromptContext(
            prompts=prompts,
            template=template,
            requirement="Implement add(a, b)",
            language="en",
            project_context=None,
        )
    )
    assert "proportional to the task" in init_msgs[0].content
    assert "N/A:" in init_msgs[0].content

    rev_msgs = build_spec_messages(
        SpecPromptContext(
            prompts=prompts,
            template=template,
            requirement="Implement add(a, b)",
            language="en",
            project_context=None,
            previous_spec=("1", "## Background / Goal\nAdd.\n"),
            feedback=[
                ApprovalFeedback(
                    approval_id="app-1",
                    reviewer="ai-reviewer",
                    decision="REQUEST_CHANGES",
                    comment="fix",
                )
            ],
        )
    )
    assert "duplicate `REQ-<n>`" in rev_msgs[0].content
    assert "minimal, targeted edits" in rev_msgs[0].content
