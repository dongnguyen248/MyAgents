from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from asf.agents._shared.security import SecretMatch
from asf.agents.base import AgentRuntime
from asf.agents.loading import load_task_prompts, load_task_template
from asf.agents.task.agent import TaskAgent, TaskSettings
from asf.agents.task.factory import build_task_agent
from asf.agents.task.prompts import format_milestone_dependency_rules
from asf.agents.task.repair import DEFAULT_MAX_TASK_REPAIRS, MAX_FULL_REPAIR_CHARS
from asf.configuration.platform import PlatformConfig
from asf.contracts.models import (
    AgentRequest,
    Artifact,
    ModelResponse,
    ModelUsage,
)
from asf.models.errors import ModelGatewayError
from asf.models.fake import ScriptedModelGateway

_T0 = datetime(2026, 1, 1, tzinfo=UTC)

_PLAN_TEXT = """\
# PLAN: Graph Plan
## Linked SPEC
ID: spec-1
Version: 1
## Milestones
### M1: Base
- Deliverables: base
- Acceptance criteria: ok
- Depends on: none
### M2: Core
- Deliverables: core
- Acceptance criteria: ok
- Depends on: M1
### M3: Branch A
- Deliverables: branch a
- Acceptance criteria: ok
- Depends on: M2
### M4: Branch B
- Deliverables: branch b
- Acceptance criteria: ok
- Depends on: M2
### M5: Leaf B
- Deliverables: leaf b
- Acceptance criteria: ok
- Depends on: M4
"""


def _make_artifacts() -> tuple[Artifact, Artifact]:
    spec = Artifact(
        id="spec-1",
        type="SPEC",
        name="SPEC.md",
        version="1",
        content={"text": "# SPEC\nBuild graph feature"},
        created_by="agent-spec",
        created_at=_T0,
    )
    plan = Artifact(
        id="plan-1",
        type="PLAN",
        name="PLAN.md",
        version="1",
        content={"text": _PLAN_TEXT},
        created_by="agent-plan",
        created_at=_T0,
        metadata={"specArtifactId": "spec-1", "specVersion": "1"},
    )
    return spec, plan


def _make_request() -> AgentRequest:
    spec, plan = _make_artifacts()
    return AgentRequest(
        request_id="req-1",
        task_id="task-1",
        project_id="proj-1",
        workflow_id="wf-1",
        agent_id="agent-task",
        input={"language": "en"},
        artifacts=[spec, plan],
        context={"attempt": 1},
    )


def _task(tid: str, mref: str, deps: list[str] | None = None) -> dict[str, object]:
    return {
        "id": tid,
        "title": f"Task {tid}",
        "milestoneRef": mref,
        "description": f"Implement {tid}",
        "acceptanceCriteria": [f"{tid} works"],
        "dependsOn": deps or [],
        "expectedFiles": [f"src/{tid.lower()}.py"],
        "verificationHint": f"pytest tests/test_{tid.lower()}.py",
    }


def _agent(
    script: list[object], *, repair_attempts: int = 2
) -> tuple[TaskAgent, ScriptedModelGateway]:
    gw = ScriptedModelGateway(script)
    seq = iter(range(1, 50))
    runtime = AgentRuntime(models=gw, clock=lambda: _T0, new_id=lambda: f"id-{next(seq)}")
    agent = TaskAgent(
        runtime,
        TaskSettings(
            prompts=load_task_prompts(),
            template=load_task_template(Path("templates")),
            model="test-model",
            repair_attempts=repair_attempts,
        ),
    )
    return agent, gw


def test_prompt_lists_allowed_ancestor_milestones() -> None:
    _, plan = _make_artifacts()
    rules = format_milestone_dependency_rules(plan.to_contract())
    expected = "M5 (direct dependsOn: M4): allowed task dependsOn milestones = [M1, M2, M4, M5]"
    assert expected in rules
    assert "Every milestone listed below MUST have >= 1 task assigned." in rules
    assert "Never drop a meaningful dependency" in rules


def test_indirect_ancestor_dependency_passes_without_repair() -> None:
    # M5 -> M4 -> M2 -> M1: T5 in M5 depending on T1 in M1 is valid
    reply = json.dumps(
        {
            "tasks": [
                _task("T1", "M1"),
                _task("T2", "M2", ["T1"]),
                _task("T3", "M3", ["T2"]),
                _task("T4", "M4", ["T2"]),
                _task("T5", "M5", ["T1", "T4"]),
            ]
        }
    )
    agent, gw = _agent([reply])
    res = agent.execute(_make_request())
    assert res.status == "SUCCESS"
    assert len(gw.requests) == 1
    assert len(res.artifacts) == 1
    assert "repairsAttempted" not in res.artifacts[0].metadata


def test_missing_milestone_and_non_ancestor_dep_repaired_and_usage_summed() -> None:
    # Bad: M3 omitted, T4 in M5 depends on T3 in M3 (if M3 existed) or T3 in M4 -> M3 missing
    bad = ModelResponse(
        content=json.dumps(
            {
                "tasks": [
                    _task("T1", "M1"),
                    _task("T2", "M2", ["T1"]),
                    _task("T3", "M4", ["T2"]),
                    _task("T4", "M5", ["T3"]),
                ]
            }
        ),
        model="test-model",
        usage=ModelUsage(prompt_tokens=100, completion_tokens=50),
        finish_reason="stop",
    )
    # Cross-milestone bad on M5->M3 when M3 is present:
    bad2 = ModelResponse(
        content=json.dumps(
            {
                "tasks": [
                    _task("T1", "M1"),
                    _task("T2", "M2", ["T1"]),
                    _task("T3", "M3", ["T2"]),
                    _task("T4", "M4", ["T2"]),
                    _task("T5", "M5", ["T3"]),
                ]
            }
        ),
        model="test-model",
        usage=ModelUsage(prompt_tokens=110, completion_tokens=60),
        finish_reason="stop",
    )
    fixed = ModelResponse(
        content=json.dumps(
            {
                "tasks": [
                    _task("T1", "M1"),
                    _task("T2", "M2", ["T1"]),
                    _task("T3", "M3", ["T2"]),
                    _task("T4", "M4", ["T2"]),
                    _task("T5", "M5", ["T4"]),
                ]
            }
        ),
        model="test-model",
        usage=ModelUsage(prompt_tokens=120, completion_tokens=70),
        finish_reason="stop",
    )
    agent, gw = _agent([bad, bad2, fixed], repair_attempts=2)
    res = agent.execute(_make_request())
    assert res.status == "SUCCESS"
    assert len(gw.requests) == 3
    assert "Milestone M3 has no tasks assigned" in gw.requests[1].messages[-1].content
    assert "M3 is not an ancestor of M5" in gw.requests[2].messages[-1].content
    meta = res.artifacts[0].metadata
    assert meta["repairsAttempted"] == 2
    assert meta["usage"] == {"promptTokens": 330, "completionTokens": 180}


def test_repair_exhausted_fails_closed_without_artifact_and_sums_usage() -> None:
    bad = ModelResponse(
        content=json.dumps(
            {
                "tasks": [
                    _task("T1", "M1"),
                    _task("T2", "M2", ["T1"]),
                    _task("T3", "M4", ["T2"]),
                    _task("T4", "M5", ["T3"]),
                ]
            }
        ),
        model="test-model",
        usage=ModelUsage(prompt_tokens=50, completion_tokens=20),
        finish_reason="stop",
    )
    agent, gw = _agent([bad, bad, bad], repair_attempts=2)
    res = agent.execute(_make_request())
    assert res.status == "FAILED"
    assert res.artifacts == []
    assert len(gw.requests) == 3
    err = res.errors[0]
    assert err.code == "LLM_INVALID_RESPONSE"
    assert err.details["repairsAttempted"] == 2
    assert err.details["promptTokens"] == 150
    assert err.details["completionTokens"] == 60


def test_truncated_response_is_never_repaired() -> None:
    truncated = ModelResponse(
        content='{"tasks": [{"id": "T1"',
        model="test-model",
        usage=ModelUsage(prompt_tokens=50, completion_tokens=4096),
        finish_reason="length",
    )
    agent, gw = _agent([truncated], repair_attempts=2)
    res = agent.execute(_make_request())
    assert res.status == "FAILED"
    assert res.errors[0].code == "LLM_OUTPUT_TRUNCATED"
    assert len(gw.requests) == 1


def test_secret_in_reply_repairs_to_placeholder_and_succeeds() -> None:
    secret_val = "Bear" + "er " + "A1b2C3d4E5f6G7h8I9j0K1l2"
    bad_with_secret = json.dumps(
        {
            "tasks": [
                {**_task("T1", "M1"), "description": f"Use {secret_val}"},
                _task("T2", "M2", ["T1"]),
                _task("T3", "M3", ["T2"]),
                _task("T4", "M4", ["T2"]),
                _task("T5", "M5", ["T4"]),
            ]
        }
    )
    clean_reply = json.dumps(
        {
            "tasks": [
                {**_task("T1", "M1"), "description": "Use <SECRET>"},
                _task("T2", "M2", ["T1"]),
                _task("T3", "M3", ["T2"]),
                _task("T4", "M4", ["T2"]),
                _task("T5", "M5", ["T4"]),
            ]
        }
    )
    agent, gw = _agent([bad_with_secret, clean_reply], repair_attempts=2)
    res = agent.execute(_make_request())
    assert res.status == "SUCCESS"
    assert len(gw.requests) == 2
    assert secret_val not in gw.requests[1].messages[-1].content
    assert "<SECRET>" in gw.requests[1].messages[-1].content


def test_valid_output_containing_secret_fails_closed_after_repair(monkeypatch: object) -> None:
    placeholder = "PLACEHOLDER_VALID_SECRET"
    monkeypatch.setattr(  # type: ignore[attr-defined]
        "asf.agents.task.repair.scan_secrets",
        lambda _content, _path: [
            SecretMatch(
                pattern_name="test_secret",
                file_path="TASK.json",
                line_number=1,
                matched_text=placeholder,
            )
        ],
    )
    valid_with_secret = json.dumps(
        {
            "tasks": [
                {**_task("T1", "M1"), "description": f"Use {placeholder}"},
                _task("T2", "M2", ["T1"]),
                _task("T3", "M3", ["T2"]),
                _task("T4", "M4", ["T2"]),
                _task("T5", "M5", ["T4"]),
            ]
        }
    )
    agent, gw = _agent([valid_with_secret] * 3, repair_attempts=2)
    res = agent.execute(_make_request())
    assert res.status == "FAILED"
    assert res.errors[0].code == "LLM_INVALID_RESPONSE"
    assert "test_secret" in res.errors[0].message
    assert "preview" in res.errors[0].details["secretMatches"][0]
    assert res.artifacts == []
    assert len(gw.requests) == 3


def test_repair_response_over_8000_chars_preserves_full_context() -> None:
    long_note = " ".join(f"detail-{i}" for i in range(600))
    bad_large = json.dumps(
        {
            "tasks": [
                {**_task("T1", "M1"), "description": long_note},
                {**_task("T2", "M2", ["T1"]), "description": long_note},
                {**_task("T3", "M4", ["T2"]), "description": long_note},
                {**_task("T4", "M5", ["T3"]), "description": "KEEP_THIS_TAIL_MARKER"},
            ]
        }
    )
    assert len(bad_large) > 8000
    fixed = json.dumps(
        {
            "tasks": [
                _task("T1", "M1"),
                _task("T2", "M2", ["T1"]),
                _task("T3", "M3", ["T2"]),
                _task("T4", "M4", ["T2"]),
                _task("T5", "M5", ["T4"]),
            ]
        }
    )
    agent, gw = _agent([bad_large, fixed], repair_attempts=2)
    res = agent.execute(_make_request())
    assert res.status == "SUCCESS"
    assert len(gw.requests) == 2
    assert "KEEP_THIS_TAIL_MARKER" in gw.requests[1].messages[-1].content
    assert res.artifacts[0].metadata["repairsAttempted"] == 1


def test_oversized_repair_response_fails_closed_instead_of_truncating() -> None:
    huge_desc = " ".join(f"word{i}" for i in range(9000))
    oversized_bad = json.dumps({"tasks": [{**_task("T1", "M1"), "description": huge_desc}]})
    assert len(oversized_bad) > MAX_FULL_REPAIR_CHARS
    agent, gw = _agent([oversized_bad], repair_attempts=2)
    res = agent.execute(_make_request())
    assert res.status == "FAILED"
    assert res.errors[0].code == "LLM_INVALID_RESPONSE"
    assert "too large to repair" in res.errors[0].message.lower()
    assert res.artifacts == []
    assert len(gw.requests) == 1


def test_long_file_paths_in_task_reply_are_not_false_positive_secrets() -> None:
    long_paths = [
        "src/features/command_log/components/CommandLogPanelView.tsx",
        "src/features/command_log/services/commandLogStreamClient.ts",
        "tests/features/command_log/command_log_integration_spec.py",
    ]
    tasks = [
        {**_task("T1", "M1"), "expectedFiles": [long_paths[0]]},
        {**_task("T2", "M2", ["T1"]), "expectedFiles": [long_paths[1]]},
        {**_task("T3", "M3", ["T2"]), "expectedFiles": [long_paths[2]]},
        _task("T4", "M4", ["T2"]),
        _task("T5", "M5", ["T4"]),
    ]
    agent, gw = _agent([json.dumps({"tasks": tasks})], repair_attempts=2)
    res = agent.execute(_make_request())
    assert res.status == "SUCCESS"
    assert len(gw.requests) == 1
    assert len(res.artifacts) == 1


def test_random_40_char_base64_secret_rejected_without_leaking_match() -> None:
    secret_val = "".join(["Ab3+Cd7/", "Ef9=Gh12", "Ij34Kl56", "Mn78Op90", "Qr12St34"])
    assert len(secret_val) == 40
    reply = json.dumps(
        {
            "tasks": [
                {**_task("T1", "M1"), "description": f"cfg={secret_val}"},
                _task("T2", "M2", ["T1"]),
                _task("T3", "M3", ["T2"]),
                _task("T4", "M4", ["T2"]),
                _task("T5", "M5", ["T4"]),
            ]
        }
    )
    agent, gw = _agent([reply] * 3, repair_attempts=2)
    res = agent.execute(_make_request())
    assert res.status == "FAILED"
    err = res.errors[0]
    assert err.code == "LLM_INVALID_RESPONSE"
    assert secret_val not in err.message
    assert secret_val not in json.dumps(err.details)
    assert err.details["secretMatches"][0]["pattern"] == "aws_secret_access_key"
    assert "preview" in err.details["secretMatches"][0]
    assert len(gw.requests) == 3


def test_private_key_bearer_and_jwt_rejected_with_pattern_and_line() -> None:
    priv = "-----BEGIN " + "PRIVATE KEY-----"
    bearer = "Bear" + "er " + "A1b2C3d4E5f6G7h8I9j0K1l2"
    jwt = ".".join(
        ["eyJ" + "hbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NTY3ODkwIn0", "SflKxwRJSMeKKF2QT4"]
    )
    for expected_pattern, payload in (
        ("private_key", priv),
        ("bearer_token", bearer),
        ("jwt_token", jwt),
    ):
        reply = json.dumps({"tasks": [{**_task("T1", "M1"), "description": payload}]})
        agent, gw = _agent([reply] * 3, repair_attempts=2)
        res = agent.execute(_make_request())
        assert res.status == "FAILED"
        err = res.errors[0]
        assert err.code == "LLM_INVALID_RESPONSE"
        assert payload not in err.message
        assert payload not in json.dumps(err.details)
        patterns = {m["pattern"] for m in err.details["secretMatches"]}
        assert expected_pattern in patterns
        assert all(
            "line" in m and "preview" in m and "matched_text" not in m
            for m in err.details["secretMatches"]
        )
        assert len(gw.requests) == 3


def test_json_keys_named_secret_do_not_trigger_secret_scan() -> None:
    from asf.agents.task.repair import _scan_task_secrets

    resp = ModelResponse(
        content=json.dumps({"api_key": "placeholder_long_identifier_1234567890"}),
        model="test-model",
        usage=ModelUsage(prompt_tokens=10, completion_tokens=10),
        finish_reason="stop",
    )
    assert _scan_task_secrets(resp) == []


def test_gateway_error_during_repair_fails_closed() -> None:
    bad = json.dumps({"tasks": [_task("T1", "M1")]})
    agent, gw = _agent(
        [bad, ModelGatewayError("INTEGRATION_UNAVAILABLE", "gateway down")],
        repair_attempts=2,
    )
    res = agent.execute(_make_request())
    assert res.status == "FAILED"
    assert res.errors[0].code == "INTEGRATION_UNAVAILABLE"
    assert res.artifacts == []
    assert len(gw.requests) == 2


def test_build_task_agent_enables_repair_by_default() -> None:
    gw = ScriptedModelGateway([])
    runtime = AgentRuntime(models=gw, clock=lambda: _T0, new_id=lambda: "id-1")
    agent = build_task_agent(runtime, PlatformConfig(), Path("templates"))
    assert agent._repair_attempts == DEFAULT_MAX_TASK_REPAIRS
