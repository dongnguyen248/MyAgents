from __future__ import annotations

import logging
from typing import Any

import pytest

from asf.agents.base import AgentRuntime
from asf.agents.fix import FixAgent, FixSettings
from asf.agents.fix.prompts import FixPrompts
from asf.agents.implement.agent import ImplementAgent, ImplementSettings
from asf.agents.implement.prompts import ImplementPrompts
from asf.contracts.models import Artifact
from asf.models.fake import ScriptedModelGateway
from asf.tools.fake import InMemoryRepository
from tests.unit.implement_helpers import (
    T_AWARE,
    counter_id,
    make_implement_request,
    make_valid_changeset_reply,
)


def _project_ctx(syntax_gate: dict[str, Any] | None) -> dict[str, Any]:
    cfg: dict[str, Any] = {}
    if syntax_gate is not None:
        cfg["syntaxGate"] = syntax_gate
    return {"id": "p1", "name": "P1", "configuration": cfg}


def _implement_agent(*replies: str, repair_attempts: int = 0) -> ImplementAgent:
    gateway = ScriptedModelGateway(list(replies))
    return ImplementAgent(
        AgentRuntime(gateway, lambda: T_AWARE, counter_id("impl-")),
        InMemoryRepository(),
        ImplementSettings(
            prompts=ImplementPrompts("Return a ChangeSet"),
            edit_format="json",
            repair_attempts=repair_attempts,
        ),
    )


def _fix_agent(*replies: str, repair_attempts: int = 0) -> FixAgent:
    gateway = ScriptedModelGateway(list(replies))
    return FixAgent(
        AgentRuntime(gateway, lambda: T_AWARE, counter_id("fix-")),
        InMemoryRepository(),
        FixSettings(
            prompts=FixPrompts("Return a replacement ChangeSet"),
            edit_format="json",
            repair_attempts=repair_attempts,
        ),
    )


def _fix_request_with_project(project_ctx: dict[str, Any], expected: list[str]) -> Any:
    setup_reply = make_valid_changeset_reply(
        changes=[{"path": expected[0], "operation": "create", "content": "x = 1\n"}]
    )
    impl = _implement_agent(setup_reply)
    impl_req = make_implement_request(
        project_context=_project_ctx({"mode": "off"}),
        expected_files=expected,
    )
    impl_res = impl.execute(impl_req)
    assert impl_res.status == "SUCCESS"
    code = impl_res.artifacts[0]
    review = Artifact(
        id="review-1",
        type="CODE_REVIEW",
        name="CODE_REVIEW.md",
        version="1",
        content={
            "format": "json",
            "text": "Changes requested",
            "review": {"findings": [], "verdict": "CHANGES_REQUESTED"},
        },
        created_by="agent-review",
        created_at=T_AWARE,
        metadata={"codeArtifactId": code.id, "codeVersion": code.version, "taskItemId": "T1"},
    )
    target_req = make_implement_request(project_context=project_ctx, expected_files=expected)
    return target_req.model_copy(
        update={"agent_id": "agent-fix", "artifacts": [*target_req.artifacts, code, review]}
    )


@pytest.mark.parametrize(
    ("syntax_gate", "expect_success", "expect_observe_log"),
    [
        ({"mode": "off"}, True, False),
        ({"mode": "observe"}, True, True),
        ({"mode": "enforce"}, False, False),
        (None, True, True),
    ],
    ids=["off", "observe", "enforce", "absent-defaults-to-observe"],
)
def test_implement_agent_wires_syntax_gate_modes(
    syntax_gate: dict[str, Any] | None,
    expect_success: bool,
    expect_observe_log: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad_reply = make_valid_changeset_reply(
        changes=[{"path": "src/calculator.py", "operation": "create", "content": "def f()\n"}]
    )
    replies = [bad_reply] if expect_success else [bad_reply, bad_reply]
    agent = _implement_agent(*replies)
    req = make_implement_request(
        project_context=_project_ctx(syntax_gate),
        expected_files=["src/calculator.py"],
    )
    caplog.set_level(logging.INFO)
    res = agent.execute(req)
    if expect_success:
        assert res.status == "SUCCESS"
    else:
        assert res.status == "FAILED"
        assert "syntaxIssues" in res.errors[0].details
    has_observe = "Syntax gate (observe):" in caplog.text
    assert has_observe is expect_observe_log


def test_implement_agent_honors_exclude_paths_in_enforce() -> None:
    bad_reply = make_valid_changeset_reply(
        changes=[{"path": "generated/bad.py", "operation": "create", "content": "def f()\n"}]
    )
    agent = _implement_agent(bad_reply)
    req = make_implement_request(
        project_context=_project_ctx({"mode": "enforce", "excludePaths": ["generated/**"]}),
        expected_files=["generated/bad.py"],
    )
    res = agent.execute(req)
    assert res.status == "SUCCESS"


@pytest.mark.parametrize(
    ("syntax_gate", "expect_success", "expect_observe_log"),
    [
        ({"mode": "off"}, True, False),
        ({"mode": "observe"}, True, True),
        ({"mode": "enforce"}, False, False),
        (None, True, True),
    ],
    ids=["off", "observe", "enforce", "absent-defaults-to-observe"],
)
def test_fix_agent_wires_syntax_gate_modes(
    syntax_gate: dict[str, Any] | None,
    expect_success: bool,
    expect_observe_log: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad_reply = make_valid_changeset_reply(
        changes=[{"path": "src/calculator.py", "operation": "create", "content": "def f()\n"}]
    )
    replies = [bad_reply] if expect_success else [bad_reply, bad_reply]
    agent = _fix_agent(*replies)
    req = _fix_request_with_project(_project_ctx(syntax_gate), ["src/calculator.py"])
    caplog.set_level(logging.INFO)
    res = agent.execute(req)
    if expect_success:
        assert res.status == "SUCCESS"
    else:
        assert res.status == "FAILED"
        assert "syntaxIssues" in res.errors[0].details
    has_observe = "Syntax gate (observe):" in caplog.text
    assert has_observe is expect_observe_log


def test_fix_agent_honors_exclude_paths_in_enforce() -> None:
    bad_reply = make_valid_changeset_reply(
        changes=[{"path": "generated/bad.py", "operation": "create", "content": "def f()\n"}]
    )
    agent = _fix_agent(bad_reply)
    req = _fix_request_with_project(
        _project_ctx({"mode": "enforce", "excludePaths": ["generated/**"]}),
        ["generated/bad.py"],
    )
    res = agent.execute(req)
    assert res.status == "SUCCESS"
