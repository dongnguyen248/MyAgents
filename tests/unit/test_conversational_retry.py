"""Tests for concise follow-up retries in SpecAgent and PlanAgent (T003)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from asf.agents.base import AgentRuntime
from asf.agents.plan.agent import PlanAgent, PlanSettings
from asf.agents.plan.prompts import PlanPrompts, PlanTemplate
from asf.agents.spec.agent import SpecAgent, SpecSettings
from asf.agents.spec.prompts import SpecPrompts, SpecTemplate
from asf.contracts.models import AgentRequest, Artifact
from asf.integrations.conversational_prompt import ConversationalGateway
from asf.integrations.openai_compatible import OpenAICompatibleGateway


class _QueuedTransport:
    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.payloads: list[dict[str, Any]] = []

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
    ) -> tuple[int, Mapping[str, str], bytes]:
        self.payloads.append(json.loads(body.decode("utf-8")))
        content = self._replies.pop(0)
        resp = {
            "id": f"cmp-{len(self.payloads)}",
            "choices": [
                {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }
        return 200, {}, json.dumps(resp).encode("utf-8")


def _runtime(transport: _QueuedTransport) -> AgentRuntime:
    gw = ConversationalGateway(
        OpenAICompatibleGateway(
            base_url="https://api.example.com/v1",
            model="muse",
            api_key="test-key",
            transport=transport,
        )
    )
    return AgentRuntime(
        models=gw,
        clock=lambda: datetime(2026, 12, 1, tzinfo=UTC),
        new_id=lambda: "id-1",
    )


def test_spec_agent_conversational_retry_is_concise_and_keeps_thread_key() -> None:
    good_spec = (
        "# Login Spec\n\n"
        "## Overview\nLogin flow.\n\n"
        "## Functional Requirements\n- FR-1: Auth.\n\n"
        "## Acceptance Criteria\n- AC-1: Works.\n"
    )
    transport = _QueuedTransport(["# Login Spec\nOnly overview.", good_spec])
    agent = SpecAgent(
        _runtime(transport),
        SpecSettings(
            prompts=SpecPrompts(
                system="You are a spec writer. Write detailed specs.",
                revision="Revise spec.",
            ),
            template=SpecTemplate(
                text="# Spec",
                required_sections=[
                    "## Overview",
                    "## Functional Requirements",
                    "## Acceptance Criteria",
                ],
            ),
            model="muse",
        ),
    )
    req = AgentRequest(
        request_id="req-spec-1",
        task_id="t1",
        project_id="p1",
        workflow_id="wf",
        agent_id="agent-spec",
        input={"requirement": "Build OAuth2 login " + ("detail " * 250), "language": "en"},
        metadata={"attempt": 1},
    )
    res = agent.execute(req)
    assert res.status == "SUCCESS"
    assert len(transport.payloads) == 2
    first_msgs = transport.payloads[0]["messages"]
    retry_msgs = transport.payloads[1]["messages"]
    assert [m["role"] for m in first_msgs] == ["user"]
    assert [m["role"] for m in retry_msgs] == ["user"]
    assert transport.payloads[0]["user"] == "agent-spec:req-spec-1"
    assert transport.payloads[1]["user"] == "agent-spec:req-spec-1"
    assert len(retry_msgs[0]["content"]) <= 0.3 * len(first_msgs[0]["content"])


def test_plan_agent_conversational_retry_is_concise_and_keeps_thread_key() -> None:
    good_plan = (
        "# Plan\n\n"
        "## Overview\nPlan overview.\n\n"
        "## Linked SPEC\n- ID: spec-1\n- Version: 1\n\n"
        "## Milestones\n### M1: Auth\n- Deliverables: auth.py\n"
        "- Depends on: none\n- Acceptance criteria: tests pass\n"
    )
    transport = _QueuedTransport(["# Plan\nMissing milestones.", good_plan])
    agent = PlanAgent(
        _runtime(transport),
        PlanSettings(
            prompts=PlanPrompts(
                system="You are a planner. Write detailed plans.",
                revision="Revise plan.",
            ),
            template=PlanTemplate(
                text="# Plan",
                required_sections=["## Overview", "## Linked SPEC", "## Milestones"],
            ),
            model="muse",
        ),
    )
    spec_art = Artifact(
        id="spec-1",
        type="SPEC",
        name="SPEC.md",
        version="1",
        content={"format": "markdown", "text": "# Spec\n" + ("details " * 100)},
        created_by="agent-spec",
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    req = AgentRequest(
        request_id="req-plan-1",
        task_id="t1",
        project_id="p1",
        workflow_id="wf",
        agent_id="agent-plan",
        artifacts=[spec_art],
        input={"language": "en"},
        metadata={"attempt": 1},
    )
    res = agent.execute(req)
    assert res.status == "SUCCESS"
    assert len(transport.payloads) == 2
    first_msgs = transport.payloads[0]["messages"]
    retry_msgs = transport.payloads[1]["messages"]
    assert [m["role"] for m in first_msgs] == ["user"]
    assert [m["role"] for m in retry_msgs] == ["user"]
    assert transport.payloads[0]["user"] == "agent-plan:req-plan-1"
    assert transport.payloads[1]["user"] == "agent-plan:req-plan-1"
    assert len(retry_msgs[0]["content"]) <= 0.3 * len(first_msgs[0]["content"])
