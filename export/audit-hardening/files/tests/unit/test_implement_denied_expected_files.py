"""F-12: a task item asking for a denied file fails clearly, never silently.

The prompt for the ImplementAgent embeds the content of every ``expectedFiles``
entry, so a ``.env`` in that list must stop the step with an explicit error
instead of feeding a secret to the model (or crashing the run).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from asf.agents.base import AgentRuntime
from asf.agents.implement.agent import ImplementAgent, ImplementSettings
from asf.agents.loading import load_implement_prompts
from asf.models.fake import ScriptedModelGateway
from asf.tools.local import LocalRepository
from tests.unit.implement_helpers import (
    T_AWARE,
    counter_id,
    make_implement_request,
    make_valid_changeset_reply,
)


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (root / ".env").write_text("ASF_SECRET=hunter2\n", encoding="utf-8")
    return root


def _agent(repository: Any) -> tuple[ImplementAgent, ScriptedModelGateway]:
    gateway = ScriptedModelGateway([make_valid_changeset_reply()])
    runtime = AgentRuntime(
        models=gateway,
        clock=lambda: T_AWARE,
        new_id=counter_id("guard-"),
    )
    agent = ImplementAgent(
        runtime,
        repository,
        ImplementSettings(
            prompts=load_implement_prompts(),
            model="test-model",
            parameters={"temperature": 0.3},
            edit_format="json",
            repair_attempts=0,
        ),
    )
    return agent, gateway


def test_expected_file_pointing_at_denied_file_fails_clearly(tmp_path: Path) -> None:
    agent, gateway = _agent(LocalRepository(_project(tmp_path)))

    result = agent.execute(make_implement_request(expected_files=[".env"]))

    assert result.status == "FAILED"
    assert result.errors[0].code == "REPOSITORY_PATH_DENIED"
    assert "must not be read" in result.errors[0].message
    assert "hunter2" not in result.errors[0].message
    assert not gateway.requests


def test_expected_file_pointing_at_symlink_fails_without_crashing(tmp_path: Path) -> None:
    root = _project(tmp_path)
    os.symlink(root / ".env", root / "env-link.txt")
    agent, gateway = _agent(LocalRepository(root))

    result = agent.execute(make_implement_request(expected_files=["env-link.txt"]))

    assert result.status == "FAILED"
    assert result.errors[0].code == "REPOSITORY_ERROR"
    assert "hunter2" not in result.errors[0].message
    assert not gateway.requests


def test_expected_file_that_does_not_exist_is_still_skipped(tmp_path: Path) -> None:
    agent, gateway = _agent(LocalRepository(_project(tmp_path)))

    result = agent.execute(make_implement_request(expected_files=["src/new_file.py"]))

    assert result.status != "FAILED"
    assert len(gateway.requests) == 1
