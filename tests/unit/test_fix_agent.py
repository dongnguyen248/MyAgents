from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from asf.agents.base import AgentRuntime
from asf.agents.fix import FixAgent, FixSettings, build_fix_agent
from asf.agents.fix.prompts import FixPrompts
from asf.configuration.platform import PlatformConfig
from asf.contracts.models import AgentRequest, Artifact
from asf.models.errors import ModelGatewayError
from asf.models.fake import ScriptedModelGateway
from asf.tools.fake import InMemoryRepository
from asf.tools.ports import FileTooLargeError, RepositoryError
from tests.unit._fake_secrets import fake_secret
from tests.unit.contract_models import validator_for
from tests.unit.implement_helpers import (
    T_AWARE,
    counter_id,
    make_agent_and_gateway,
    make_implement_request,
    make_valid_changeset_reply,
)


def fix_request() -> AgentRequest:
    request = make_implement_request()
    implement, _ = make_agent_and_gateway([make_valid_changeset_reply()])
    result = implement.execute(request)
    if result.status != "SUCCESS":
        raise AssertionError("Implement fixture failed")
    code = result.artifacts[0]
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
    return request.model_copy(
        update={"agent_id": "agent-fix", "artifacts": [*request.artifacts, code, review]}
    )


def fix_agent(
    replies: list[Any],
    repository: InMemoryRepository | None = None,
    *,
    repair_attempts: int = 0,
) -> tuple[FixAgent, ScriptedModelGateway]:
    gateway = ScriptedModelGateway(replies)
    return FixAgent(
        AgentRuntime(gateway, lambda: T_AWARE, counter_id("fix-")),
        repository or InMemoryRepository(),
        FixSettings(
            prompts=FixPrompts("Return a complete replacement ChangeSet"),
            # This suite was written against the legacy JSON contract:
            # pin it (and no repair loop) explicitly.
            edit_format="json",
            repair_attempts=repair_attempts,
        ),
    ), gateway


def test_fix_creates_replacement_with_traceability_and_contract():
    agent, gateway = fix_agent([make_valid_changeset_reply()])
    request = fix_request()
    result = agent.execute(request)
    assert result.status == "SUCCESS"
    code = result.artifacts[0]
    original = next(a for a in request.artifacts if a.type == "CODE")
    assert code.version == "2"
    assert code.metadata["revisionOf"] == original.id
    assert code.metadata["fixedReviewIds"] == ["review-1"]
    assert code.metadata["fixedTestReportIds"] == []
    assert code.metadata["baseRef"] == "main"
    assert code.content["changeSet"]["changes"][0]["operation"] == "create"
    assert result.metrics.revision_count == 1
    assert len(gateway.requests) == 1
    validator_for("Artifact").validate(code.to_contract())
    validator_for("AgentResult").validate(result.to_contract())


@pytest.mark.parametrize(
    "change",
    [
        "wrong-agent",
        "missing-code",
        "missing-task",
        "missing-report",
        "stale-id",
        "stale-version",
        "wrong-task",
        "wrong-ref",
        "attempt",
        "unknown",
        "bad-code",
        "bad-task",
        "bad-version",
        "duplicate-report",
    ],
)
def test_fix_rejects_invalid_input_without_model_call(change: str):
    request = fix_request()
    artifacts = list(request.artifacts)
    if change == "wrong-agent":
        request = request.model_copy(update={"agent_id": "wrong"})
    elif change.startswith("missing-"):
        kind = {"missing-code": "CODE", "missing-task": "TASK", "missing-report": "CODE_REVIEW"}[
            change
        ]
        artifacts = [a for a in artifacts if a.type != kind]
    elif change in {"stale-id", "stale-version", "wrong-task"}:
        report = artifacts[-1]
        key = {
            "stale-id": "codeArtifactId",
            "stale-version": "codeVersion",
            "wrong-task": "taskItemId",
        }[change]
        artifacts[-1] = report.model_copy(update={"metadata": {**report.metadata, key: "wrong"}})
    elif change == "wrong-ref":
        request = request.model_copy(update={"input": {**request.input, "ref": "other"}})
    elif change == "attempt":
        request = request.model_copy(update={"metadata": {"attempt": True}})
    elif change == "unknown":
        artifacts.append(artifacts[0].model_copy(update={"type": "UNKNOWN"}))
    elif change == "bad-code":
        artifacts[-2] = artifacts[-2].model_copy(update={"content": {"text": "bad"}})
    elif change == "bad-task":
        artifacts[2] = artifacts[2].model_copy(update={"content": {"text": "{}"}})
    elif change == "bad-version":
        artifacts[0] = artifacts[0].model_copy(update={"version": "0"})
    elif change == "duplicate-report":
        artifacts.append(artifacts[-1])
    request = request.model_copy(update={"artifacts": artifacts})
    agent, gateway = fix_agent([])
    result = agent.execute(request)
    assert result.status == "REJECTED"
    assert not result.artifacts
    assert not gateway.requests


@pytest.mark.parametrize(
    "reply",
    ["", "not-json", "[]", '{"changes":[]}', '{"changes":[{}]}'],
)
def test_fix_rejects_invalid_model_reply(reply: str):
    agent, _ = fix_agent([reply])
    result = agent.execute(fix_request())
    assert result.status == "FAILED"
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"
    # Unified policy: invalid model replies are retryable (see
    # agents/_shared/model_errors); the retry policy decides.
    assert result.errors[0].retryable is True
    assert not result.artifacts


def test_fix_invalid_reply_error_keeps_the_parse_cause():
    # "Invalid replacement ChangeSet" alone is undiagnosable: the
    # recorded error must keep WHY the reply was rejected (plus the
    # reply's size and finish reason), because the next fix attempt is
    # told this error verbatim and a human reads it on the run page.
    agent, _ = fix_agent(["not-json"])
    result = agent.execute(fix_request())
    assert result.status == "FAILED"
    error = result.errors[0]
    assert error.message == "Invalid replacement ChangeSet"
    assert error.details["cause"]
    assert error.details["replyChars"] == len("not-json")
    assert error.details["finishReason"] == "stop"


def test_fix_previous_attempt_error_reaches_the_prompt():
    # A re-attempt (step retry / resumed run) carries the previous
    # rejection in its input; it must reach the model's payload so the
    # model can correct that specific failure instead of repeating it.
    agent, gateway = fix_agent([make_valid_changeset_reply()])
    base = fix_request()
    request = base.model_copy(
        update={
            "input": {
                **base.input,
                "previousFixError": (
                    "LLM_INVALID_RESPONSE: Invalid replacement ChangeSet"
                    ' — {"cause": "Invalid JSON"}'
                ),
            },
        }
    )
    result = agent.execute(request)
    assert result.status == "SUCCESS"
    payload = json.loads(gateway.requests[0].messages[1].content)
    assert "Invalid replacement ChangeSet" in payload["previousAttemptError"]

    agent, gateway = fix_agent([make_valid_changeset_reply()])
    result = agent.execute(fix_request())
    assert result.status == "SUCCESS"
    payload = json.loads(gateway.requests[0].messages[1].content)
    assert "previousAttemptError" not in payload


@pytest.mark.parametrize(
    ("path", "operation"),
    [("src/other.py", "create"), (".env", "create"), ("src/calculator.py", "delete")],
)
def test_fix_enforces_scope_and_base_existence(path: str, operation: str):
    change: dict[str, Any] = {"path": path, "operation": operation}
    if operation != "delete":
        change["content"] = "value = 1"
    agent, _ = fix_agent([json.dumps({"changes": [change]})])
    result = agent.execute(fix_request())
    assert result.status == "FAILED"
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"


def test_fix_create_for_existing_file_is_treated_as_modify():
    """The replacement is relative to the original base ref, where the
    file did not exist — but a local workspace already holds the
    implemented file, so the model's "create" is normalized to the
    "modify" it means instead of failing the run (Dong's live case)."""
    repository = InMemoryRepository({"main": {"src/calculator.py": "value = 0"}})
    agent, _ = fix_agent([make_valid_changeset_reply()], repository)
    result = agent.execute(fix_request())
    assert result.status == "SUCCESS"
    code = result.artifacts[0]
    assert code.content["changeSet"]["changes"][0]["operation"] == "modify"


def test_fix_modify_for_missing_file_is_treated_as_create():
    change = {"path": "src/calculator.py", "operation": "modify", "content": "value = 1"}
    agent, _ = fix_agent([json.dumps({"changes": [change]})])
    result = agent.execute(fix_request())
    assert result.status == "SUCCESS"
    code = result.artifacts[0]
    assert code.content["changeSet"]["changes"][0]["operation"] == "create"


def test_fix_secret_rejection_never_echoes_value():
    secret = fake_secret("aws_access")
    reply = make_valid_changeset_reply(
        changes=[{"path": "src/calculator.py", "operation": "create", "content": secret}]
    )
    agent, _ = fix_agent([reply])
    result = agent.execute(fix_request())
    assert result.status == "FAILED"
    assert "secretIssues" in result.errors[0].details
    assert secret not in json.dumps(result.to_contract())


@pytest.mark.parametrize("error_code", ["LLM_TIMEOUT", "LLM_RATE_LIMITED"])
def test_fix_preserves_gateway_errors(error_code: str):
    agent, _ = fix_agent([ModelGatewayError(error_code, "Model unavailable")])
    result = agent.execute(fix_request())
    assert result.status == "FAILED"
    assert result.errors[0].code == error_code


def test_fix_repository_error_is_explicit_and_does_not_call_model():
    class BrokenRepository(InMemoryRepository):
        def read_file(self, path: str, ref: str, max_bytes: int = 256_000) -> str:
            raise RepositoryError("Unavailable")

    agent, gateway = fix_agent([], BrokenRepository())
    result = agent.execute(fix_request())
    assert result.status == "FAILED"
    assert result.errors[0].code == "REPOSITORY_ERROR"
    assert not gateway.requests


def test_fix_oversized_base_does_not_call_model():
    class OversizedRepository(InMemoryRepository):
        def read_file(self, path: str, ref: str, max_bytes: int = 256_000) -> str:
            raise FileTooLargeError(path, ref, max_bytes)

    agent, gateway = fix_agent([], OversizedRepository())
    result = agent.execute(fix_request())
    assert result.errors[0].code == "VALIDATION_FAILED"
    assert result.status == "REJECTED"
    assert not result.events
    assert not gateway.requests


def test_fix_complete_replacement_remains_relative_to_original_base():
    repo = InMemoryRepository({"main": {"src/calculator.py": "value = 1"}})
    request = fix_request()
    code = next(a for a in request.artifacts if a.type == "CODE")
    updated = code.model_copy(
        update={
            "content": {
                "text": "Previous complete code",
                "changeSet": {
                    "changes": [
                        {"path": "src/calculator.py", "operation": "modify", "content": "value = 2"}
                    ]
                },
            }
        }
    )
    request = request.model_copy(
        update={"artifacts": [updated if a.type == "CODE" else a for a in request.artifacts]}
    )
    reply = make_valid_changeset_reply(
        changes=[{"path": "src/calculator.py", "operation": "modify", "content": "value = 3"}]
    )
    agent, _ = fix_agent([reply], repo)
    result = agent.execute(request)
    assert result.status == "SUCCESS"
    assert repo.read_file("src/calculator.py", "main") == "value = 1"
    assert result.artifacts[0].metadata["baseRef"] == "main"


def test_fix_factory_loads_packaged_prompts():
    root = Path(__file__).resolve().parents[2]
    platform = PlatformConfig()
    runtime = AgentRuntime(ScriptedModelGateway([]), lambda: T_AWARE, counter_id())
    agent = build_fix_agent(runtime, platform, root / "templates", InMemoryRepository())
    assert agent.metadata.id == "agent-fix"


@pytest.mark.parametrize(
    "project",
    ["invalid-json", "[]", {"enabledSkills": "not-a-list"}, {"enabledSkills": [" "]}],
)
def test_fix_rejects_invalid_project_context_before_model(project: Any):
    request = fix_request().model_copy(update={"context": {"project": project}})
    agent, gateway = fix_agent([])
    result = agent.execute(request)
    assert result.status == "REJECTED"
    assert not gateway.requests


@pytest.mark.parametrize("files", [None, [], "module.py", [42], ["../outside.py"], ["a", "a"]])
def test_fix_rejects_malformed_expected_files(files: Any):
    request = fix_request()
    task = next(a for a in request.artifacts if a.type == "TASK")
    task_data = json.loads(task.content["text"])
    task_data["tasks"][0]["expectedFiles"] = files
    replacement = task.model_copy(update={"content": {"text": json.dumps(task_data)}})
    request = request.model_copy(
        update={
            "artifacts": [replacement if a.type == "TASK" else a for a in request.artifacts],
        }
    )
    agent, gateway = fix_agent([])
    result = agent.execute(request)
    assert result.status == "REJECTED"
    assert not gateway.requests


def test_fix_uses_one_enabled_skills_line_and_no_skill_contents():
    request = fix_request().model_copy(
        update={
            "context": {"project": json.dumps({"enabledSkills": ["python", "testing"]})},
        }
    )
    agent, gateway = fix_agent([make_valid_changeset_reply()])
    result = agent.execute(request)
    assert result.status == "SUCCESS"
    system = gateway.requests[0].messages[0].content
    assert system.count("Enabled skills:") == 1
    assert "Enabled skills: python, testing" in system


def test_fix_enforces_raw_reply_size(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("asf.agents.fix.agent.MAX_REPLY_CHARS", 20)
    agent, _ = fix_agent([make_valid_changeset_reply()])
    result = agent.execute(fix_request())
    assert result.status == "FAILED"
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"


def test_fix_enforces_rendered_size(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("asf.agents.fix.agent.MAX_TEXT_CHARS", 1)
    agent, _ = fix_agent([make_valid_changeset_reply()])
    result = agent.execute(fix_request())
    assert result.status == "FAILED"
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"


def test_fix_handles_repository_failure_during_generated_validation():
    class LaterFailure(InMemoryRepository):
        def __init__(self) -> None:
            super().__init__()
            self.reads = 0

        def read_file(self, path: str, ref: str, max_bytes: int = 256_000) -> str:
            self.reads += 1
            if self.reads > 1:
                raise RepositoryError("Unavailable")
            return super().read_file(path, ref, max_bytes)

    agent, gateway = fix_agent([make_valid_changeset_reply()], LaterFailure())
    result = agent.execute(fix_request())
    assert result.status == "FAILED"
    assert result.errors[0].code == "REPOSITORY_ERROR"
    assert len(gateway.requests) == 1


@pytest.mark.parametrize("text", ["[]", '{"tasks":null}', '{"tasks":[]}'])
def test_fix_rejects_task_without_unique_item(text: str):
    request = fix_request()
    request = request.model_copy(
        update={
            "artifacts": [
                a.model_copy(update={"content": {"text": text}}) if a.type == "TASK" else a
                for a in request.artifacts
            ],
        }
    )
    agent, gateway = fix_agent([])
    result = agent.execute(request)
    assert result.status == "REJECTED"
    assert not gateway.requests


@pytest.mark.parametrize("language", [None, "", 42])
def test_fix_rejects_invalid_language(language: Any):
    request = fix_request()
    request = request.model_copy(update={"input": {**request.input, "language": language}})
    agent, gateway = fix_agent([])
    result = agent.execute(request)
    assert result.status == "REJECTED"
    assert not gateway.requests


_TWO_FILE_CHANGES = [
    {
        "path": "src/calculator.py",
        "operation": "create",
        "content": "def add(a, b):\n    return a + b\n",
    },
    {
        "path": "src/extra.py",
        "operation": "create",
        "content": "def extra():\n    return 1\n",
    },
]

_EDITED_CALCULATOR = "def add(a, b):\n    return a + b  # sum of the two operands\n"


def two_file_fix_request() -> AgentRequest:
    request = make_implement_request(expected_files=["src/calculator.py", "src/extra.py"])
    implement, _ = make_agent_and_gateway([make_valid_changeset_reply(changes=_TWO_FILE_CHANGES)])
    result = implement.execute(request)
    if result.status != "SUCCESS":
        raise AssertionError("Implement fixture failed")
    code = result.artifacts[0]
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
    return request.model_copy(
        update={"agent_id": "agent-fix", "artifacts": [*request.artifacts, code, review]}
    )


def fix_agent_blocks(
    replies: list[Any],
    *,
    repair_attempts: int = 0,
    repository: InMemoryRepository | None = None,
) -> tuple[FixAgent, ScriptedModelGateway]:
    gateway = ScriptedModelGateway(replies)
    return FixAgent(
        AgentRuntime(gateway, lambda: T_AWARE, counter_id("fix-")),
        repository or InMemoryRepository(),
        FixSettings(
            prompts=FixPrompts("Return a complete replacement ChangeSet"),
            edit_format="blocks",
            repair_attempts=repair_attempts,
        ),
    ), gateway


def fix_request_with(
    previous_changes: list[dict[str, Any]], expected_files: list[str]
) -> AgentRequest:
    request = make_implement_request(expected_files=expected_files)
    implement, _ = make_agent_and_gateway([make_valid_changeset_reply(changes=previous_changes)])
    result = implement.execute(request)
    if result.status != "SUCCESS":
        raise AssertionError("Implement fixture failed")
    code = result.artifacts[0]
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
    return request.model_copy(
        update={"agent_id": "agent-fix", "artifacts": [*request.artifacts, code, review]}
    )


_DOC_V1 = "# Root cause\n\nFirst draft.\n"
_DOC_V2 = "# Root cause\n\nRevised draft.\n"
_DOC_CREATE_REPLY = "CREATE: docs/x.md\n<<<<<<< FILE\n" + _DOC_V2 + ">>>>>>> FILE\n"


def test_fix_blocks_create_replaces_a_file_the_previous_changeset_created():
    """Repro of the live MESSENGER failure: the previous changeset
    created docs/x.md (nothing was ever written to disk), and the fix
    reply replaces it wholesale with a CREATE section. The parser
    rejected that with "the file already exists" and the run died."""
    request = fix_request_with(
        [{"path": "docs/x.md", "operation": "create", "content": _DOC_V1}],
        ["docs/x.md"],
    )
    agent, _ = fix_agent_blocks([_DOC_CREATE_REPLY])
    result = agent.execute(request)
    assert result.status == "SUCCESS"
    changes = result.artifacts[0].content["changeSet"]["changes"]
    assert changes == [{"path": "docs/x.md", "operation": "create", "content": _DOC_V2}]


def test_fix_json_create_replaces_a_file_the_previous_changeset_created():
    request = fix_request_with(
        [{"path": "docs/x.md", "operation": "create", "content": _DOC_V1}],
        ["docs/x.md"],
    )
    reply = json.dumps(
        {"changes": [{"path": "docs/x.md", "operation": "create", "content": _DOC_V2}]}
    )
    agent, _ = fix_agent([reply])
    result = agent.execute(request)
    assert result.status == "SUCCESS"
    changes = result.artifacts[0].content["changeSet"]["changes"]
    assert changes == [{"path": "docs/x.md", "operation": "create", "content": _DOC_V2}]


def test_fix_blocks_create_for_a_base_file_still_fails():
    """A CREATE for a path the base snapshot holds (on disk / an
    expected file) is still the collision it always was — the
    allowance covers only previous-changeset creations."""
    request = fix_request_with(
        [{"path": "src/calculator.py", "operation": "create", "content": "x = 1\n"}],
        ["docs/x.md", "src/calculator.py"],
    )
    repository = InMemoryRepository({"main": {"docs/x.md": "# Base doc\n"}})
    agent, _ = fix_agent_blocks([_DOC_CREATE_REPLY], repository=repository)
    result = agent.execute(request)
    assert result.status == "FAILED"
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"
    assert "Cannot create 'docs/x.md': the file already exists" in result.errors[0].message


def test_fix_blocks_create_for_a_previous_modify_still_fails():
    """A previous changeset MODIFY of a base file is not a pending
    creation: the path is in the base snapshot, so CREATE for it
    keeps failing."""
    request = fix_request_with(
        [{"path": "src/calculator.py", "operation": "create", "content": "value = 1\n"}],
        ["src/calculator.py"],
    )
    code = next(a for a in request.artifacts if a.type == "CODE")
    updated = code.model_copy(
        update={
            "content": {
                "text": "Previous complete code",
                "changeSet": {
                    "changes": [
                        {
                            "path": "src/calculator.py",
                            "operation": "modify",
                            "content": "value = 2\n",
                        }
                    ]
                },
            }
        }
    )
    request = request.model_copy(
        update={"artifacts": [updated if a.type == "CODE" else a for a in request.artifacts]}
    )
    repository = InMemoryRepository({"main": {"src/calculator.py": "value = 1\n"}})
    reply = "CREATE: src/calculator.py\n<<<<<<< FILE\nvalue = 3\n>>>>>>> FILE\n"
    agent, _ = fix_agent_blocks([reply], repository=repository)
    result = agent.execute(request)
    assert result.status == "FAILED"
    assert "Cannot create 'src/calculator.py': the file already exists" in result.errors[0].message


_BASE_DOC = "# Base doc\n\nOld text.\n"
_REPAIR_REPLY = "FILE: docs/x.md\n<<<<<<< SEARCH\nOld text.\n=======\nNew text.\n>>>>>>> REPLACE\n"


def _collision_request() -> AgentRequest:
    return fix_request_with(
        [{"path": "src/calculator.py", "operation": "create", "content": "x = 1\n"}],
        ["docs/x.md", "src/calculator.py"],
    )


def test_fix_repair_prompt_carries_the_colliding_files_content():
    """When a CREATE still collides (a base file), the repair
    request shows the model the file's current content, so it can
    answer with SEARCH/REPLACE blocks against real text."""
    repository = InMemoryRepository({"main": {"docs/x.md": _BASE_DOC}})
    agent, gateway = fix_agent_blocks(
        [_DOC_CREATE_REPLY, _REPAIR_REPLY], repair_attempts=1, repository=repository
    )
    result = agent.execute(_collision_request())
    assert result.status == "SUCCESS"
    repair_message = gateway.requests[1].messages[-1].content
    assert "the file already exists" in repair_message
    assert "Current content of docs/x.md:" in repair_message
    assert "Old text." in repair_message
    changes = result.artifacts[0].content["changeSet"]["changes"]
    by_path = {change["path"]: change for change in changes}
    assert by_path["docs/x.md"]["content"] == "# Base doc\n\nNew text.\n"


def test_fix_repair_prompt_caps_the_colliding_files_content():
    big = "# Base doc\n\n" + "x" * 9000 + "\n"
    repository = InMemoryRepository({"main": {"docs/x.md": big}})
    agent, gateway = fix_agent_blocks(
        [_DOC_CREATE_REPLY, _REPAIR_REPLY], repair_attempts=1, repository=repository
    )
    result = agent.execute(_collision_request())
    # The repair SEARCH cannot match the capped content, so the run
    # still fails — the point is what the repair request contained.
    assert result.status == "FAILED"
    repair_message = gateway.requests[1].messages[-1].content
    assert "x" * 9000 not in repair_message
    assert "x" * 100 in repair_message


def test_fix_create_collision_on_committed_ts_file_repairs_and_preserves_unrelated() -> None:
    """CREATE on committed commandLog.ts repairs via FILE+SEARCH/REPLACE; preserves others."""
    ts_path = "src/shared/types/commandLog.ts"
    other_path = "src/shared/types/other.ts"
    repository = InMemoryRepository(
        {
            "main": {
                ts_path: "export interface CommandLog { id: string; }\n",
                other_path: "export const OTHER = 1;\n",
            }
        }
    )
    request = fix_request_with(
        [{"path": other_path, "operation": "modify", "content": "export const OTHER = 2;\n"}],
        [ts_path, other_path],
    )
    bad_create = (
        f"CREATE: {ts_path}\n"
        "<<<<<<< FILE\nexport interface CommandLog { id: number; }\n>>>>>>> FILE\n"
    )
    good_repair = (
        f"FILE: {ts_path}\n<<<<<<< SEARCH\nexport interface CommandLog {{ id: string; }}\n"
        "=======\nexport interface CommandLog { id: string; exitCode: number; }\n>>>>>>> REPLACE\n"
    )
    agent, gateway = fix_agent_blocks(
        [bad_create, good_repair], repair_attempts=1, repository=repository
    )
    result = agent.execute(request)
    assert result.status == "SUCCESS"
    assert "<current_file_content>" in gateway.requests[1].messages[-1].content
    changes = {c["path"]: c for c in result.artifacts[0].content["changeSet"]["changes"]}
    assert changes[ts_path]["operation"] == "modify"
    assert "exitCode: number" in changes[ts_path]["content"]
    assert changes[other_path]["content"] == "export const OTHER = 2;\n"


def test_fix_create_collision_exhausted_returns_invalid_response_without_corruption() -> None:
    """Unrepairable CREATE collision exhausts repair limit cleanly with LLM_INVALID_RESPONSE."""
    ts_path = "src/shared/types/commandLog.ts"
    repository = InMemoryRepository(
        {"main": {ts_path: "export interface CommandLog { id: string; }\n"}}
    )
    request = fix_request_with(
        [{"path": ts_path, "operation": "modify", "content": "export interface CommandLog {}\n"}],
        [ts_path],
    )
    bad_create = (
        f"CREATE: {ts_path}\n"
        "<<<<<<< FILE\nexport interface CommandLog { id: number; }\n>>>>>>> FILE\n"
    )
    agent, _ = fix_agent_blocks([bad_create, bad_create], repair_attempts=1, repository=repository)
    result = agent.execute(request)
    assert result.status == "FAILED"
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"
    assert "the file already exists" in result.errors[0].message


def test_fix_blocks_mode_replacement_is_cumulative():
    reply = (
        "FILE: src/calculator.py\n"
        "<<<<<<< SEARCH\n"
        "    return a + b\n"
        "=======\n"
        "    return a + b  # sum of the two operands\n"
        ">>>>>>> REPLACE\n"
    )
    agent, _ = fix_agent_blocks([reply])
    result = agent.execute(two_file_fix_request())
    assert result.status == "SUCCESS"
    changes = result.artifacts[0].content["changeSet"]["changes"]
    by_path = {change["path"]: change for change in changes}
    assert set(by_path) == {"src/calculator.py", "src/extra.py"}
    assert by_path["src/calculator.py"]["content"] == _EDITED_CALCULATOR
    assert by_path["src/extra.py"]["operation"] == "create"
    assert by_path["src/extra.py"]["content"] == "def extra():\n    return 1\n"


def legacy_report_fix_request() -> AgentRequest:
    request = fix_request()
    code = next(a for a in request.artifacts if a.type == "CODE")
    legacy_report = Artifact(
        id="test-report-1",
        type="TEST_REPORT",
        name="Test report",
        version="1",
        content={
            "format": "json",
            "report": {
                "commands": [
                    {
                        "argv": ["python", "-m", "pytest", "-q"],
                        "exitCode": 5,
                        "stdout": "",
                        "stderr": "no tests ran",
                        "durationMs": 12,
                    }
                ],
                "verdict": "FAIL",
                "summary": "FAIL: 0/1 commands passed",
            },
            "text": "FAIL: 0/1 commands passed",
        },
        created_by="agent-test",
        created_at=T_AWARE,
        metadata={
            "codeArtifactId": code.id,
            "codeVersion": code.version,
            "taskItemId": "T1",
        },
    )
    artifacts = [a for a in request.artifacts if a.type != "CODE_REVIEW"]
    return request.model_copy(update={"artifacts": [*artifacts, legacy_report]})


def test_fix_consumes_a_legacy_test_report_without_relabels():
    # TEST_REPORT artifacts stored before the relabels key existed must
    # still load: the report body has no schema in the contract and
    # every reader uses .get, so the key is optional — pinned here by
    # running a whole fix on a legacy report.
    request = legacy_report_fix_request()
    report = next(a for a in request.artifacts if a.type == "TEST_REPORT")
    assert "relabels" not in report.content["report"]
    validator_for("Artifact").validate(report.to_contract())
    agent, _ = fix_agent([make_valid_changeset_reply()])
    result = agent.execute(request)
    assert result.status == "SUCCESS"
    assert result.artifacts[0].metadata["fixedTestReportIds"] == ["test-report-1"]


def test_fix_json_mode_replacement_is_cumulative():
    # FIX-3 item 2-fix: the JSON path now composes the reply onto the
    # effective state exactly like edit blocks. (This test previously
    # pinned the delta behaviour — a one-file reply silently dropping
    # the other previous file — which was the defect being fixed.)
    reply = make_valid_changeset_reply(
        changes=[
            {
                "path": "src/calculator.py",
                "operation": "create",
                "content": _EDITED_CALCULATOR,
            }
        ]
    )
    agent, _ = fix_agent([reply])
    result = agent.execute(two_file_fix_request())
    assert result.status == "SUCCESS"
    changes = result.artifacts[0].content["changeSet"]["changes"]
    by_path = {change["path"]: change for change in changes}
    assert set(by_path) == {"src/calculator.py", "src/extra.py"}
    assert by_path["src/calculator.py"]["content"] == _EDITED_CALCULATOR
    assert by_path["src/extra.py"]["operation"] == "create"
    assert by_path["src/extra.py"]["content"] == "def extra():\n    return 1\n"


def test_fix_json_intentional_delete_of_previous_file_passes_the_guard():
    reply = make_valid_changeset_reply(
        changes=[
            {
                "path": "src/calculator.py",
                "operation": "create",
                "content": _EDITED_CALCULATOR,
            },
            {"path": "src/extra.py", "operation": "delete"},
        ]
    )
    agent, _ = fix_agent([reply])
    result = agent.execute(two_file_fix_request())
    assert result.status == "SUCCESS"
    changes = result.artifacts[0].content["changeSet"]["changes"]
    # The deleted file was created by the previous changeset, so
    # relative to the base it simply never exists: no delete change.
    assert [change["path"] for change in changes] == ["src/calculator.py"]


def test_fix_blocks_intentional_delete_of_previous_file_passes_the_guard():
    reply = (
        "FILE: src/calculator.py\n"
        "<<<<<<< SEARCH\n"
        "    return a + b\n"
        "=======\n"
        "    return a + b  # sum of the two operands\n"
        ">>>>>>> REPLACE\n"
        "DELETE: src/extra.py\n"
    )
    agent, _ = fix_agent_blocks([reply])
    result = agent.execute(two_file_fix_request())
    assert result.status == "SUCCESS"
    changes = result.artifacts[0].content["changeSet"]["changes"]
    assert [change["path"] for change in changes] == ["src/calculator.py"]


def _fix_request_with(expected_files: list[str], changes: list[dict[str, Any]]) -> AgentRequest:
    request = make_implement_request(expected_files=expected_files)
    implement, _ = make_agent_and_gateway([make_valid_changeset_reply(changes=changes)])
    result = implement.execute(request)
    if result.status != "SUCCESS":
        raise AssertionError("Implement fixture failed")
    code = result.artifacts[0]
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
    return request.model_copy(
        update={"agent_id": "agent-fix", "artifacts": [*request.artifacts, code, review]}
    )


def _base_file_delete_request() -> AgentRequest:
    return _fix_request_with(
        ["src/calculator.py", "src/legacy.py"],
        [
            {
                "path": "src/calculator.py",
                "operation": "create",
                "content": "def add(a, b):\n    return a + b\n",
            }
        ],
    )


def test_fix_json_delete_of_base_file_records_a_delete_change():
    repository = InMemoryRepository({"main": {"src/legacy.py": "legacy = 1\n"}})
    reply = make_valid_changeset_reply(changes=[{"path": "src/legacy.py", "operation": "delete"}])
    agent, _ = fix_agent([reply], repository)
    result = agent.execute(_base_file_delete_request())
    assert result.status == "SUCCESS"
    changes = result.artifacts[0].content["changeSet"]["changes"]
    by_path = {change["path"]: change for change in changes}
    assert set(by_path) == {"src/calculator.py", "src/legacy.py"}
    assert by_path["src/legacy.py"]["operation"] == "delete"


def test_fix_blocks_delete_of_base_file_records_a_delete_change():
    repository = InMemoryRepository({"main": {"src/legacy.py": "legacy = 1\n"}})
    gateway = ScriptedModelGateway(["DELETE: src/legacy.py\n"])
    agent = FixAgent(
        AgentRuntime(gateway, lambda: T_AWARE, counter_id("fix-")),
        repository,
        FixSettings(
            prompts=FixPrompts("Return a complete replacement ChangeSet"),
            edit_format="blocks",
            repair_attempts=0,
        ),
    )
    result = agent.execute(_base_file_delete_request())
    assert result.status == "SUCCESS"
    changes = result.artifacts[0].content["changeSet"]["changes"]
    by_path = {change["path"]: change for change in changes}
    assert set(by_path) == {"src/calculator.py", "src/legacy.py"}
    assert by_path["src/legacy.py"]["operation"] == "delete"


def _ghost_fix_request() -> AgentRequest:
    return _fix_request_with(
        ["src/calculator.py", "src/extra.py", "src/ghost.py"], _TWO_FILE_CHANGES
    )


def test_fix_json_delete_of_missing_file_is_repaired():
    bad = make_valid_changeset_reply(changes=[{"path": "src/ghost.py", "operation": "delete"}])
    good = make_valid_changeset_reply(
        changes=[
            {
                "path": "src/calculator.py",
                "operation": "create",
                "content": _EDITED_CALCULATOR,
            }
        ]
    )
    agent, gateway = fix_agent([bad, good], repair_attempts=1)
    result = agent.execute(_ghost_fix_request())
    assert result.status == "SUCCESS"
    assert result.output["repairs"] == 1
    assert len(gateway.requests) == 2
    changes = result.artifacts[0].content["changeSet"]["changes"]
    assert {change["path"] for change in changes} == {
        "src/calculator.py",
        "src/extra.py",
    }


def test_fix_blocks_delete_of_missing_file_is_repaired():
    good = (
        "FILE: src/calculator.py\n"
        "<<<<<<< SEARCH\n"
        "    return a + b\n"
        "=======\n"
        "    return a + b  # sum of the two operands\n"
        ">>>>>>> REPLACE\n"
    )
    agent, gateway = fix_agent_blocks(["DELETE: src/ghost.py\n", good], repair_attempts=1)
    result = agent.execute(_ghost_fix_request())
    assert result.status == "SUCCESS"
    assert result.output["repairs"] == 1
    assert len(gateway.requests) == 2


def test_fix_delete_of_missing_file_fails_after_repair_exhausted():
    bad = make_valid_changeset_reply(changes=[{"path": "src/ghost.py", "operation": "delete"}])
    agent, _ = fix_agent([bad, bad], repair_attempts=1)
    result = agent.execute(_ghost_fix_request())
    assert result.status == "FAILED"
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"
    assert result.errors[0].message == "Delete target does not exist: src/ghost.py"
    assert result.errors[0].details["path"] == "src/ghost.py"


def test_fix_deleting_every_previous_file_is_a_repairable_error():
    reply = make_valid_changeset_reply(
        changes=[
            {"path": "src/calculator.py", "operation": "delete"},
            {"path": "src/extra.py", "operation": "delete"},
        ]
    )
    agent, _ = fix_agent([reply, reply], repair_attempts=1)
    result = agent.execute(two_file_fix_request())
    assert result.status == "FAILED"
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"
    assert "empty" in result.errors[0].message


def test_completeness_guard_rejects_a_silent_drop():
    """Unit-level only, by construction: after the compose step a
    silent drop cannot occur end to end (composition starts from
    every previous change), so this branch of the guard is
    unreachable through the agent. It is pinned here so a future
    parse/compose change that bypasses composition fails loudly
    instead of quietly shrinking the replacement."""
    from asf.agents._shared.repair import RepairableOutputError
    from asf.agents.fix.compose import check_completeness
    from asf.tools.changeset import ChangeSet

    previous = ChangeSet.model_validate(
        {
            "changes": [
                {"path": "src/a.py", "operation": "create", "content": "a = 1\n"},
                {"path": "src/b.py", "operation": "create", "content": "b = 1\n"},
            ]
        }
    )
    edits = ChangeSet.model_validate(
        {"changes": [{"path": "src/a.py", "operation": "modify", "content": "a = 2\n"}]}
    )
    dropped = ChangeSet.model_validate(
        {"changes": [{"path": "src/a.py", "operation": "modify", "content": "a = 2\n"}]}
    )
    with pytest.raises(RepairableOutputError) as caught:
        check_completeness(previous, edits, dropped)
    assert caught.value.details["missingPaths"] == ["src/b.py"]


def test_completeness_guard_accepts_carry_over_and_explicit_delete():
    """Companion to the silent-drop test above: the guard must stay
    silent for the two legitimate ways a previous path leaves the
    edits — carried over untouched, or explicitly deleted."""
    from asf.agents.fix.compose import check_completeness
    from asf.tools.changeset import ChangeSet

    previous = ChangeSet.model_validate(
        {
            "changes": [
                {"path": "src/a.py", "operation": "create", "content": "a = 1\n"},
                {"path": "src/b.py", "operation": "create", "content": "b = 1\n"},
            ]
        }
    )
    edits = ChangeSet.model_validate(
        {"changes": [{"path": "src/a.py", "operation": "modify", "content": "a = 2\n"}]}
    )
    carried = ChangeSet.model_validate(
        {
            "changes": [
                {"path": "src/a.py", "operation": "modify", "content": "a = 2\n"},
                {"path": "src/b.py", "operation": "create", "content": "b = 1\n"},
            ]
        }
    )
    check_completeness(previous, edits, carried)
    delete_edits = ChangeSet.model_validate(
        {"changes": [{"path": "src/b.py", "operation": "delete"}]}
    )
    shrunk = ChangeSet.model_validate(
        {"changes": [{"path": "src/a.py", "operation": "create", "content": "a = 1\n"}]}
    )
    check_completeness(previous, delete_edits, shrunk)


def test_delete_target_check_names_a_missing_path():
    from asf.agents._shared.repair import RepairableOutputError
    from asf.agents.fix.compose import check_delete_targets
    from asf.tools.changeset import ChangeSet

    edits = ChangeSet.model_validate({"changes": [{"path": "src/ghost.py", "operation": "delete"}]})
    with pytest.raises(RepairableOutputError) as caught:
        check_delete_targets({"src/a.py": "a = 1\n"}, edits)
    assert caught.value.details["path"] == "src/ghost.py"
    check_delete_targets({"src/ghost.py": "g = 1\n"}, edits)


def test_fix_create_on_dirty_worktree_pending_create_keeps_create_and_replaces(tmp_path: Path):
    import subprocess

    from asf.tools.local import LocalRepository

    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "dev@example.com"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Dev"], cwd=tmp_path, check=True, capture_output=True
    )
    (tmp_path / "base.py").write_text("base = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "base.py"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)

    # Dirty worktree has file created by CODE v1 on disk, NOT committed to main.
    dirty_target = tmp_path / "src" / "calculator.py"
    dirty_target.parent.mkdir(parents=True, exist_ok=True)
    dirty_target.write_text("def add(a, b): return a - b\n", encoding="utf-8")

    repo = LocalRepository(tmp_path)
    new_create = (
        "CREATE: src/calculator.py\n"
        "<<<<<<< FILE\n"
        "def add(a, b):\n    return a + b + 1\n"
        ">>>>>>> FILE\n"
    )
    agent, _ = fix_agent_blocks([new_create], repair_attempts=1, repository=repo)
    result = agent.execute(fix_request())
    assert result.status == "SUCCESS"
    changes = result.artifacts[0].content["changeSet"]["changes"]
    assert changes[0]["operation"] == "create"
    assert "return a + b + 1" in changes[0]["content"]


def test_fix_create_on_real_git_base_file_still_collides(tmp_path: Path):
    import subprocess

    from asf.tools.local import LocalRepository

    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "dev@example.com"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Dev"], cwd=tmp_path, check=True, capture_output=True
    )
    real_file = tmp_path / "src" / "calculator.py"
    real_file.parent.mkdir(parents=True, exist_ok=True)
    real_file.write_text("base = 1\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "src/calculator.py"], cwd=tmp_path, check=True, capture_output=True
    )
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)

    repo = LocalRepository(tmp_path)
    request = fix_request_with(
        [{"path": "src/calculator.py", "operation": "modify", "content": "base = 2\n"}],
        ["src/calculator.py"],
    )
    bad_create = "CREATE: src/calculator.py\n<<<<<<< FILE\nbase = 3\n>>>>>>> FILE\n"
    agent, _ = fix_agent_blocks([bad_create, bad_create], repair_attempts=1, repository=repo)
    result = agent.execute(request)
    assert result.status == "FAILED"
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"


def test_fix_noop_changeset_escalates_without_repair():
    same_reply = make_valid_changeset_reply()
    agent, gw = fix_agent([same_reply], repair_attempts=1)
    result = agent.execute(fix_request())
    assert result.status == "FAILED"
    assert len(gw.requests) == 1
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"
    assert result.errors[0].message == "Fix không đề xuất thay đổi; xem TEST_REPORT"
    assert result.errors[0].details.get("reason") == "FIX_NO_PROGRESS"


def test_fix_identical_create_only_escalates_without_repair_while_implement_repairs():
    existing_utils = "def add(a, b):\n    return a + b\n"
    noop_create_reply = (
        f"````text\nCREATE: utils.py\n<<<<<<< FILE\n{existing_utils}>>>>>>> FILE\n````\n"
    )
    repo = InMemoryRepository({"main": {"utils.py": existing_utils}})
    agent, gw = fix_agent_blocks([noop_create_reply], repair_attempts=1, repository=repo)
    req = fix_request_with(
        [{"path": "src/other.py", "operation": "create", "content": "x = 1\n"}],
        ["utils.py", "src/other.py"],
    )
    result = agent.execute(req)
    assert result.status == "FAILED"
    assert len(gw.requests) == 1
    assert result.errors[0].code == "LLM_INVALID_RESPONSE"
    assert result.errors[0].message == "Fix không đề xuất thay đổi; xem TEST_REPORT"
    assert result.errors[0].details.get("reason") == "FIX_NO_PROGRESS"

    impl_good = "````text\nCREATE: src/new_file.py\n<<<<<<< FILE\nx = 1\n>>>>>>> FILE\n````\n"
    from asf.agents.implement.agent import ImplementAgent, ImplementSettings
    from asf.agents.loading import load_implement_prompts

    impl_gw = ScriptedModelGateway([noop_create_reply, impl_good])
    impl_agent = ImplementAgent(
        runtime=AgentRuntime(models=impl_gw, new_id=counter_id("impl-"), clock=lambda: T_AWARE),
        repository=repo,
        settings=ImplementSettings(
            prompts=load_implement_prompts(),
            edit_format="blocks",
            repair_attempts=1,
        ),
    )
    impl_res = impl_agent.execute(
        make_implement_request(expected_files=["utils.py", "src/new_file.py"])
    )
    assert impl_res.status == "SUCCESS"
    assert len(impl_gw.requests) == 2


def test_fix_noop_escalates_run_with_fix_no_progress():
    from asf.contracts.models import AgentResult, RunMetrics
    from asf.orchestrator.code_loop import ESCALATED_STAGE
    from tests.unit.test_fix_diagnostics import (
        _approve_review,
        _build_orchestrator,
        _code_artifact,
        _drive,
        _start_run,
        _test_artifact,
    )

    same_reply = make_valid_changeset_reply()
    agent, gw = fix_agent([same_reply], repair_attempts=1)
    fix_res = agent.execute(fix_request())
    assert fix_res.status == "FAILED"
    assert len(gw.requests) == 1

    def _run_fix(req: AgentRequest, _n: int) -> AgentResult:
        return fix_res.model_copy(update={"request_id": req.request_id})

    orch, _ = _build_orchestrator(
        implement_fn=lambda req, _n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-implement",
            status="SUCCESS",
            output={},
            artifacts=[
                _code_artifact(
                    req,
                    artifact_id="code-1",
                    version="1",
                    changes=[{"path": "src/app.py", "operation": "create", "content": "x = 1\n"}],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.01, revisionCount=1, attempt=1),
        ),
        review_fn=_approve_review,
        test_fn=lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "FAIL"},
            artifacts=[
                _test_artifact(
                    req,
                    artifact_id=f"rep-{n}",
                    verdict="FAIL",
                    commands=[
                        {
                            "argv": ["pytest", "-q"],
                            "exitCode": 1,
                            "stdout": "",
                            "stderr": "FAILED tests/test_app.py::test_x - AssertionError",
                        }
                    ],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.01, revisionCount=1, attempt=1),
        ),
        fix_fn=_run_fix,
    )
    started = _start_run(orch)
    run = _drive(orch, started.id)
    assert run.state.stage == ESCALATED_STAGE
    escalated_events = [
        o.event for o in run.observations if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert escalated_events
    assert escalated_events[-1].metadata.get("reason") == "FIX_NO_PROGRESS"
    assert "Fix không đề xuất thay đổi; xem TEST_REPORT" in escalated_events[-1].message


def test_fix_noop_does_not_retry_even_when_retry_on_includes_llm_invalid_response():
    from asf.configuration.platform import RetryPolicySettings
    from asf.contracts.models import AgentResult, RunMetrics
    from asf.orchestrator.code_loop import ESCALATED_STAGE, CodeLoopPolicy
    from tests.unit.test_fix_diagnostics import (
        _approve_review,
        _build_orchestrator,
        _code_artifact,
        _drive,
        _start_run,
        _test_artifact,
    )

    same_reply = make_valid_changeset_reply()
    agent, gw = fix_agent([same_reply, same_reply], repair_attempts=1)

    def _run_fix(req: AgentRequest, _n: int) -> AgentResult:
        res = agent.execute(fix_request())
        return res.model_copy(update={"request_id": req.request_id})

    orch, _ = _build_orchestrator(
        implement_fn=lambda req, _n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-implement",
            status="SUCCESS",
            output={},
            artifacts=[
                _code_artifact(
                    req,
                    artifact_id="code-1",
                    version="1",
                    changes=[{"path": "src/app.py", "operation": "create", "content": "x = 1\n"}],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.01, revisionCount=1, attempt=1),
        ),
        review_fn=_approve_review,
        test_fn=lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-test",
            status="SUCCESS",
            output={"verdict": "FAIL"},
            artifacts=[
                _test_artifact(
                    req,
                    artifact_id=f"rep-{n}",
                    verdict="FAIL",
                    commands=[
                        {
                            "argv": ["pytest", "-q"],
                            "exitCode": 1,
                            "stdout": "",
                            "stderr": "FAILED tests/test_app.py::test_x - AssertionError",
                        }
                    ],
                )
            ],
            metrics=RunMetrics(durationSeconds=0.01, revisionCount=1, attempt=1),
        ),
        fix_fn=_run_fix,
    )
    orch._code_loop = CodeLoopPolicy(
        max_fixes=3,
        fix_retry_policy=RetryPolicySettings(
            max_attempts=3,
            backoff_seconds=0,
            retry_on=["LLM_INVALID_RESPONSE"],
        ),
    )
    started = _start_run(orch)
    run = _drive(orch, started.id)
    assert len(gw.requests) == 1
    assert run.state.stage == ESCALATED_STAGE
    escalated_events = [
        o.event for o in run.observations if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert escalated_events
    assert escalated_events[-1].metadata.get("reason") == "FIX_NO_PROGRESS"


def test_fix_round_one_has_empty_attempt_history_and_records_prompt_metrics():
    fixed_reply = json.dumps(
        {
            "changes": [
                {
                    "path": "src/calculator.py",
                    "operation": "create",
                    "content": "def add(a, b):\n    return a + b + 0\n",
                }
            ]
        }
    )
    agent, gw = fix_agent([fixed_reply])
    result = agent.execute(fix_request())
    assert result.status == "SUCCESS"
    payload = json.loads(gw.requests[0].messages[1].content)
    assert "attemptHistory" not in payload
    metrics = result.output.get("fixPromptMetrics")
    assert metrics is not None
    assert metrics["fix_history_compacted_rounds"] == 0
    assert metrics["fix_prompt_chars"] > 0


def test_fix_agent_rejects_invalid_attempt_history_input():
    agent, _ = fix_agent([])
    req = fix_request()
    bad_req = req.model_copy(update={"input": {**req.input, "attemptHistory": "not-a-list"}})
    result = agent.execute(bad_req)
    assert result.status == "REJECTED"
    assert result.errors[0].code == "VALIDATION_FAILED"
