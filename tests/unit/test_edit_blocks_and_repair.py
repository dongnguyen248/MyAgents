"""Edit blocks, finish-reason handling, and the repair loop.

Covers the mandatory scenarios: truncated replies fail with
LLM_OUTPUT_TRUNCATED and are never parsed; SEARCH matching 0/1/2
times; several blocks on one file; CRLF preservation; a repair
that succeeds on the second call with summed usage; no repair on
truncation or secrets; the legacy JSON format behind its flag;
and the token-size win on a 3-line change in a 1000-line file.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from asf.agents._shared.model_call import classify_finish_reason
from asf.agents.base import AgentRuntime
from asf.agents.fix.agent import FixAgent, FixSettings
from asf.agents.fix.prompts import FixPrompts
from asf.agents.implement.agent import ImplementAgent, ImplementSettings
from asf.agents.loading import load_implement_prompts
from asf.contracts.models import (
    AgentRequest,
    Artifact,
    ModelResponse,
    ModelUsage,
)
from asf.models.fake import ScriptedModelGateway
from asf.tools.changeset import FileChange
from asf.tools.edit_blocks import EditBlockError, parse_edit_blocks
from asf.tools.fake import InMemoryRepository
from tests.unit.implement_helpers import counter_id, make_implement_request

T_AWARE = datetime(2026, 11, 5, 17, 0, tzinfo=UTC)
CALC = "def add(a, b):\n    return a + b\n\n\ndef subtract(a, b):\n    return a - b\n"


# -- finish reasons -----------------------------------------------------------


def test_finish_reason_classification():
    assert classify_finish_reason("length") == "truncated"
    assert classify_finish_reason("MAX_TOKENS") == "truncated"
    assert classify_finish_reason("stop") == "ok"
    assert classify_finish_reason("STOP") == "ok"
    assert classify_finish_reason("content_filter") == "blocked"
    assert classify_finish_reason("SAFETY") == "blocked"


# -- the parser -----------------------------------------------------------------


def test_search_must_match_exactly_once():
    existing = {"src/calculator.py": CALC}
    zero = "FILE: src/calculator.py\n<<<<<<< SEARCH\nnot in the file\n=======\nx\n>>>>>>> REPLACE\n"
    with pytest.raises(EditBlockError) as caught:
        parse_edit_blocks(zero, existing_files=existing)
    assert "matched 0 times" in str(caught.value)
    assert "src/calculator.py" in str(caught.value)

    with pytest.raises(EditBlockError) as caught:
        parse_edit_blocks(
            "FILE: f.py\n<<<<<<< SEARCH\n= a\n=======\n= b\n>>>>>>> REPLACE\n",
            existing_files={"f.py": "x = a\ny = a\n"},
        )
    assert "matched 2 times" in str(caught.value)
    assert "f.py" in str(caught.value)


def test_multiple_blocks_on_one_file_apply_in_order():
    reply = (
        "FILE: src/calculator.py\n"
        "<<<<<<< SEARCH\n    return a + b\n=======\n    return a + b  # sum\n>>>>>>> REPLACE\n"
        "<<<<<<< SEARCH\n    return a - b\n=======\n    return a - b  # diff\n>>>>>>> REPLACE\n"
    )
    changeset = parse_edit_blocks(reply, existing_files={"src/calculator.py": CALC})
    assert len(changeset.changes) == 1
    change = changeset.changes[0]
    assert change.operation == "modify"
    assert change.content is not None
    assert "return a + b  # sum" in change.content
    assert "return a - b  # diff" in change.content


def test_crlf_line_endings_are_preserved():
    crlf = CALC.replace("\n", "\r\n")
    reply = (
        "FILE: src/calculator.py\n"
        "<<<<<<< SEARCH\n    return a + b\n=======\n    return a + b  # sum\n>>>>>>> REPLACE\n"
    )
    changeset = parse_edit_blocks(reply, existing_files={"src/calculator.py": crlf})
    content = changeset.changes[0].content
    assert content is not None
    assert content == crlf.replace("return a + b", "return a + b  # sum")
    assert "\n" not in content.replace("\r\n", "")


def test_create_delete_and_scope_rules():
    reply = (
        "CREATE: src/util.py\n<<<<<<< FILE\ndef help():\n    return 1\n>>>>>>> FILE\n\n"
        "DELETE: src/old.py\n"
    )
    changeset = parse_edit_blocks(
        reply,
        existing_files={"src/old.py": "x = 1\n"},
        expected_files=["src/util.py", "src/old.py"],
    )
    by_path = {change.path: change for change in changeset.changes}
    assert by_path["src/util.py"].operation == "create"
    assert by_path["src/util.py"].content == "def help():\n    return 1\n"
    assert by_path["src/old.py"].operation == "delete"

    with pytest.raises(EditBlockError, match="not in the expected files"):
        parse_edit_blocks(
            "DELETE: src/other.py\n",
            existing_files={},
            expected_files=["src/util.py"],
        )
    with pytest.raises(EditBlockError, match="already exists"):
        parse_edit_blocks(
            "CREATE: src/util.py\n<<<<<<< FILE\nx\n>>>>>>> FILE\n",
            existing_files={"src/util.py": "y\n"},
        )
    with pytest.raises(EditBlockError, match="does not exist"):
        parse_edit_blocks(
            "FILE: src/missing.py\n<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\n",
            existing_files={},
        )
    with pytest.raises(EditBlockError, match="Unexpected line"):
        parse_edit_blocks(
            "Here is your change:\nDELETE: src/old.py\n",
            existing_files={"src/old.py": "x\n"},
        )


def test_create_for_a_replaceable_path_is_a_wholesale_replacement():
    changeset = parse_edit_blocks(
        "CREATE: src/util.py\n<<<<<<< FILE\ndef help():\n    return 2\n>>>>>>> FILE\n",
        existing_files={"src/util.py": "def help():\n    return 1\n"},
        replaceable_paths={"src/util.py"},
    )
    assert changeset.changes == [
        FileChange(
            path="src/util.py",
            operation="create",
            content="def help():\n    return 2\n",
        )
    ]


def test_create_collision_error_carries_the_path_and_its_content():
    with pytest.raises(EditBlockError) as caught:
        parse_edit_blocks(
            "CREATE: src/util.py\n<<<<<<< FILE\nx\n>>>>>>> FILE\n",
            existing_files={"src/util.py": "y\n"},
        )
    assert caught.value.path == "src/util.py"
    assert caught.value.existing_content == "y\n"


# -- the implement agent ----------------------------------------------------------


def _implement_agent(script, repo: InMemoryRepository, **kwargs):
    gateway = ScriptedModelGateway(script)
    runtime = AgentRuntime(
        models=gateway,
        clock=lambda: T_AWARE,
        new_id=counter_id("gen-"),
    )
    agent = ImplementAgent(
        runtime,
        repo,
        ImplementSettings(prompts=load_implement_prompts(), **kwargs),
    )
    return agent, gateway


def _repo_with_calc() -> InMemoryRepository:
    return InMemoryRepository({"main": {"src/calculator.py": CALC}})


GOOD_BLOCKS = (
    "FILE: src/calculator.py\n"
    "<<<<<<< SEARCH\n    return a + b\n=======\n    return a + b  # sum\n>>>>>>> REPLACE\n"
)


def _response(content: str, *, finish: str = "stop", usage=(10, 5)) -> ModelResponse:
    return ModelResponse(
        content=content,
        model="test-model",
        usage=ModelUsage(prompt_tokens=usage[0], completion_tokens=usage[1]),
        finish_reason=finish,
    )


def test_truncated_reply_fails_with_the_truncation_code_and_no_repair():
    agent, gateway = _implement_agent(
        [_response('{"changes": [{"path": "src/cal', finish="length")],
        _repo_with_calc(),
    )
    result = agent.execute(make_implement_request())
    assert result.status == "FAILED"
    assert result.errors[0].code == "LLM_OUTPUT_TRUNCATED"
    assert result.errors[0].retryable is True
    assert len(gateway.requests) == 1  # never parsed, never repaired


def test_repair_succeeds_on_the_second_call_and_sums_usage():
    bad = (
        "FILE: src/calculator.py\n"
        "<<<<<<< SEARCH\n    return a * b\n=======\n    return 0\n>>>>>>> REPLACE\n"
    )
    agent, gateway = _implement_agent(
        [_response(bad, usage=(10, 5)), _response(GOOD_BLOCKS, usage=(20, 7))],
        _repo_with_calc(),
    )
    result = agent.execute(make_implement_request())
    assert result.status == "SUCCESS"
    assert result.output["repairs"] == 1
    assert result.output["usage"] == {"promptTokens": 30, "completionTokens": 12}
    assert len(gateway.requests) == 2
    repair_messages = gateway.requests[1].messages
    # The original conversation (system + stable + per-item user
    # messages), then the bad reply echoed back, then the error.
    assert [m.role for m in repair_messages] == [
        "system",
        "user",
        "user",
        "assistant",
        "user",
    ]
    assert "matched 0 times" in repair_messages[-1].content
    assert repair_messages[3].content == bad[:8000]


def test_secret_in_scope_is_not_repaired():
    secret_blocks = (
        "FILE: src/calculator.py\n"
        "<<<<<<< SEARCH\n    return a + b\n=======\n"
        "    return 'AKIAIOSFODNN7EXAMPLE'\n>>>>>>> REPLACE\n"
    )
    agent, gateway = _implement_agent(
        [_response(secret_blocks)],
        _repo_with_calc(),
    )
    result = agent.execute(make_implement_request())
    assert result.status == "FAILED"
    assert "secret" in result.errors[0].message.lower()
    assert len(gateway.requests) == 1


def test_json_format_still_works_behind_the_flag():
    reply = json.dumps(
        {
            "changes": [
                {
                    "path": "src/calculator.py",
                    "operation": "modify",
                    "content": CALC.replace("a + b", "a + b  # sum"),
                }
            ]
        }
    )
    agent, gateway = _implement_agent(
        [_response(reply)],
        _repo_with_calc(),
        edit_format="json",
    )
    result = agent.execute(make_implement_request())
    assert result.status == "SUCCESS"
    assert result.output["repairs"] == 0


def test_blocks_are_the_default_and_the_prompt_says_so():
    agent, gateway = _implement_agent([_response(GOOD_BLOCKS)], _repo_with_calc())
    result = agent.execute(make_implement_request())
    assert result.status == "SUCCESS"
    user = gateway.requests[0].messages[-1].content
    assert "SEARCH" in user and "Full file contents only" not in user


def test_implement_create_for_an_existing_file_still_fails():
    """The replaceable-path allowance is the Fix agent's: Implement
    parses without it, so a CREATE for a file in its snapshot keeps
    failing exactly as before."""
    reply = "CREATE: src/calculator.py\n<<<<<<< FILE\nx = 1\n>>>>>>> FILE\n"
    agent, _ = _implement_agent([_response(reply), _response(reply)], _repo_with_calc())
    result = agent.execute(make_implement_request())
    assert result.status == "FAILED"
    assert "already exists" in result.errors[0].message


# -- the fix agent -----------------------------------------------------------------


def _fix_request() -> AgentRequest:
    base = make_implement_request(
        expected_files=["src/calculator.py", "src/util.py"],
    )
    code = Artifact(
        id="code-1",
        type="CODE",
        name="CODE.json",
        version="1",
        content={
            "format": "json",
            "changeSet": {
                "changes": [
                    {"path": "src/calculator.py", "operation": "create", "content": CALC},
                    {
                        "path": "src/util.py",
                        "operation": "create",
                        "content": "def help():\n    return 1\n",
                    },
                ]
            },
            "text": "code",
        },
        created_by="agent-implement",
        created_at=T_AWARE,
        metadata={
            "baseRef": "main",
            "taskItemId": "T1",
            "specArtifactId": "spec-1",
            "specVersion": "1",
            "planArtifactId": "plan-1",
            "planVersion": "1",
            "taskArtifactId": "task-1",
            "taskVersion": "1",
        },
    )
    review = Artifact(
        id="review-1",
        type="CODE_REVIEW",
        name="CODE_REVIEW.md",
        version="1",
        content={
            "format": "json",
            "review": {"findings": [], "verdict": "CHANGES_REQUESTED"},
            "text": "# Review\nVerdict: CHANGES_REQUESTED",
        },
        created_by="agent-review",
        created_at=T_AWARE,
        metadata={"codeArtifactId": "code-1", "codeVersion": "1", "taskItemId": "T1"},
    )
    return base.model_copy(
        update={
            "agent_id": "agent-fix",
            "artifacts": [*base.artifacts, code, review],
        }
    )


def _fix_agent(script, **kwargs):
    gateway = ScriptedModelGateway(script)
    runtime = AgentRuntime(
        models=gateway,
        clock=lambda: T_AWARE,
        new_id=counter_id("fix-"),
    )
    agent = FixAgent(
        runtime,
        InMemoryRepository({"main": {}}),
        FixSettings(prompts=FixPrompts("You fix one task item's CODE"), **kwargs),
    )
    return agent, gateway


def test_fix_blocks_preserve_untouched_previous_changes():
    reply = (
        "FILE: src/calculator.py\n"
        "<<<<<<< SEARCH\n    return a - b\n=======\n    return a - b  # diff\n>>>>>>> REPLACE\n"
    )
    agent, _gateway = _fix_agent([_response(reply)])
    result = agent.execute(_fix_request())
    assert result.status == "SUCCESS"
    changeset = result.artifacts[0].content["changeSet"]
    by_path = {change["path"]: change for change in changeset["changes"]}
    # The touched file carries the fix; the untouched previous
    # change (util.py) is preserved in the replacement.
    assert "return a - b  # diff" in by_path["src/calculator.py"]["content"]
    assert by_path["src/util.py"]["content"] == "def help():\n    return 1\n"
    assert result.output["repairs"] == 0


def test_fix_repair_loop_and_truncation():
    bad = "FILE: src/calculator.py\n<<<<<<< SEARCH\nnope\n=======\nx\n>>>>>>> REPLACE\n"
    good = (
        "FILE: src/calculator.py\n"
        "<<<<<<< SEARCH\n    return a - b\n=======\n    return a - b  # diff\n>>>>>>> REPLACE\n"
    )
    agent, gateway = _fix_agent(
        [
            _response(bad, usage=(3, 2)),
            _response(good, usage=(4, 3)),
        ]
    )
    result = agent.execute(_fix_request())
    assert result.status == "SUCCESS"
    assert result.output["repairs"] == 1
    assert result.output["usage"] == {"promptTokens": 7, "completionTokens": 5}

    agent2, gateway2 = _fix_agent([_response(good, finish="MAX_TOKENS")])
    result2 = agent2.execute(_fix_request())
    assert result2.status == "FAILED"
    assert result2.errors[0].code == "LLM_OUTPUT_TRUNCATED"
    assert len(gateway2.requests) == 1


# -- the size win ---------------------------------------------------------------------


def test_blocks_completion_is_far_smaller_than_full_file_json():
    lines = [f"def fn_{i}(x):\n    return x + {i}" for i in range(500)]
    big_file = "\n\n".join(lines) + "\n"
    assert big_file.count("\n") >= 1000
    changed = big_file.replace("return x + 250", "return x + 250  # patched")
    json_reply = json.dumps(
        {
            "changes": [
                {
                    "path": "src/big.py",
                    "operation": "modify",
                    "content": changed,
                }
            ]
        }
    )
    blocks_reply = (
        "FILE: src/big.py\n<<<<<<< SEARCH\ndef fn_250(x):\n    return x + 250\n"
        "=======\ndef fn_250(x):\n    return x + 250  # patched\n>>>>>>> REPLACE\n"
    )
    changeset = parse_edit_blocks(blocks_reply, existing_files={"src/big.py": big_file})
    assert changeset.changes[0].content == changed
    assert len(blocks_reply) * 4 < len(json_reply)


def test_repeated_file_sections_for_same_path_are_combined_in_order():
    reply = (
        "FILE: src/shared/types/commandLog.types.ts\n"
        "<<<<<<< SEARCH\nexport type A = string;\n"
        "=======\nexport type A = number;\n>>>>>>> REPLACE\n\n"
        "FILE: src/other.ts\n"
        "<<<<<<< SEARCH\nexport const X = 1;\n=======\nexport const X = 2;\n>>>>>>> REPLACE\n\n"
        "FILE: src/shared/types/commandLog.types.ts\n"
        "<<<<<<< SEARCH\nexport type B = boolean;\n"
        "=======\nexport type B = string;\n>>>>>>> REPLACE\n"
    )
    changeset = parse_edit_blocks(
        reply,
        existing_files={
            "src/shared/types/commandLog.types.ts": (
                "export type A = string;\nexport type B = boolean;\n"
            ),
            "src/other.ts": "export const X = 1;\n",
        },
    )
    by_path = {c.path: c.content for c in changeset.changes}
    assert (
        by_path["src/shared/types/commandLog.types.ts"]
        == "export type A = number;\nexport type B = string;\n"
    )
    assert by_path["src/other.ts"] == "export const X = 2;\n"


def test_conflicting_duplicate_sections_still_fail():
    for reply in (
        "CREATE: src/a.ts\n<<<<<<< FILE\nx\n>>>>>>> FILE\n"
        "FILE: src/a.ts\n<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\n",
        "FILE: src/a.ts\n<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\nDELETE: src/a.ts\n",
        "CREATE: src/a.ts\n<<<<<<< FILE\nx\n>>>>>>> FILE\n"
        "CREATE: src/a.ts\n<<<<<<< FILE\ny\n>>>>>>> FILE\n",
    ):
        with pytest.raises(EditBlockError, match="appears in more than one section"):
            parse_edit_blocks(
                reply, existing_files={"src/a.ts": "x\n"}, replaceable_paths={"src/a.ts"}
            )


def test_identical_create_on_existing_file_is_treated_as_noop():
    reply = (
        "CREATE: src/.gitkeep\n<<<<<<< FILE\n>>>>>>> FILE\n\n"
        "FILE: src/app.ts\n<<<<<<< SEARCH\nconst x = 1;\n=======\nconst x = 2;\n>>>>>>> REPLACE\n"
    )
    changeset = parse_edit_blocks(
        reply,
        existing_files={"src/.gitkeep": "", "src/app.ts": "const x = 1;\n"},
    )
    assert len(changeset.changes) == 1
    assert changeset.changes[0].path == "src/app.ts"
    assert changeset.changes[0].content == "const x = 2;\n"


def test_fix_invalid_response_after_repairs_escalates_instead_of_failing():
    from asf.contracts.models import AgentResult, PlatformError, RunMetrics
    from asf.orchestrator.code_loop import ESCALATED_STAGE
    from tests.unit.test_fix_diagnostics import (
        _approve_review,
        _build_orchestrator,
        _code_artifact,
        _drive,
        _start_run,
        _test_artifact,
    )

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
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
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
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
        fix_fn=lambda req, n: AgentResult(
            request_id=req.request_id,
            agent_id="agent-fix",
            status="FAILED",
            output={},
            errors=[
                PlatformError(
                    code="LLM_INVALID_RESPONSE",
                    message="Model output could not be repaired",
                    category="LLM",
                    details={"repairsAttempted": 1},
                    retryable=True,
                    timestamp=T_AWARE,
                )
            ],
            metrics=RunMetrics(durationSeconds=0.1, revisionCount=1, attempt=1),
        ),
    )
    run = _start_run(orch)
    final = _drive(orch, run.id)
    assert final.state.stage == ESCALATED_STAGE
    esc = [
        o.event
        for o in final.observations
        if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ]
    assert esc and esc[-1].metadata.get("reason") == "LLM_INVALID_RESPONSE"


def test_edit_block_error_carries_redacted_raw_reply_details():
    secret = "Bearer super-secret-token-1234567890"
    unterminated = f"CREATE: utils.py\n<<<<<<< FILE\nAUTH = '{secret}'\n> > > > > > > FILE"
    with pytest.raises(EditBlockError) as exc_info:
        parse_edit_blocks(unterminated, existing_files={})
    details = exc_info.value.details
    assert details["rawLength"] == len(unterminated)
    assert "CREATE: utils.py" in details["rawHead"]
    assert "> > > > > > > FILE" in details["rawTail"]
    assert secret not in details["rawHead"]
    assert secret not in details["rawTail"]

    for bad in ("", "just prose without blocks"):
        with pytest.raises(EditBlockError) as err_info:
            parse_edit_blocks(bad, existing_files={})
        assert err_info.value.details["rawLength"] == len(bad)
        assert "rawHead" in err_info.value.details
        assert "rawTail" in err_info.value.details


def test_implement_failure_forwards_raw_details_to_error_and_base_log(caplog):
    import logging

    bad = "CREATE: src/utils.py\n<<<<<<< FILE\ndef add(a, b):\nreturn a + b\n> > > > > > > FILE"
    agent, _ = _implement_agent([_response(bad), _response(bad)], _repo_with_calc())
    with caplog.at_level(logging.WARNING, logger="asf.agents.base"):
        result = agent.execute(make_implement_request(expected_files=["src/utils.py"]))
    assert result.status == "FAILED"
    err = result.errors[0]
    assert err.code == "LLM_INVALID_RESPONSE"
    assert err.details["rawLength"] == len(bad)
    assert "CREATE: src/utils.py" in err.details["rawHead"]
    assert "> > > > > > > FILE" in err.details["rawTail"]
    assert "editBlockError" in err.details
    assert "rawLength" in caplog.text and "rawTail" in caplog.text


def test_parse_edit_blocks_strips_outer_fence_and_preserves_indentation(caplog):
    import logging

    fenced_3 = (
        "```text\n"
        "CREATE: src/a.py\n"
        "<<<<<<< FILE\n"
        "def f(x):\n"
        "    if x:\n"
        "        return x\n"
        "    return 0\n"
        ">>>>>>> FILE\n"
        "```\n"
    )
    with caplog.at_level(logging.INFO, logger="asf.tools.edit_blocks"):
        cs = parse_edit_blocks(fenced_3, existing_files={})
    assert "fenceStripped=True" in caplog.text
    assert cs.changes[0].content == "def f(x):\n    if x:\n        return x\n    return 0\n"


def test_parse_edit_blocks_four_backtick_fence_with_inner_markdown_and_multi_create(caplog):
    import logging

    reply = (
        "````text\n"
        "CREATE: src/a.py\n"
        "<<<<<<< FILE\n"
        "def g():\n"
        "    return 1\n"
        ">>>>>>> FILE\n\n"
        "CREATE: docs/readme.md\n"
        "<<<<<<< FILE\n"
        "# Guide\n"
        "```python\n"
        "print(g())\n"
        "```\n"
        ">>>>>>> FILE\n"
        "````\n"
    )
    with caplog.at_level(logging.INFO, logger="asf.tools.edit_blocks"):
        cs = parse_edit_blocks(reply, existing_files={})
    assert "fenceStripped=True" in caplog.text
    by_path = {c.path: c.content for c in cs.changes}
    assert by_path["src/a.py"] == "def g():\n    return 1\n"
    assert "```python\nprint(g())\n```" in by_path["docs/readme.md"]


def test_parse_edit_blocks_strips_muse2api_bare_lang_outer_wrapper(caplog):
    import logging

    muse_reply = (
        "text\n\n"
        "```\n"
        "CREATE: src/utils.py\n"
        "<<<<<<< FILE\n"
        "def add(a, b):\n"
        "    return a + b\n"
        ">>>>>>> FILE\n"
        "```"
    )
    with caplog.at_level(logging.INFO, logger="asf.tools.edit_blocks"):
        cs = parse_edit_blocks(muse_reply, existing_files={})
    assert "fenceStripped=True" in caplog.text
    assert cs.changes[0].content == "def add(a, b):\n    return a + b\n"


def test_parse_edit_blocks_unmatched_outer_fence_raises_and_unfenced_still_works(caplog):
    import logging

    for bad in (
        "````text\nCREATE: src/a.py\n<<<<<<< FILE\nx = 1\n>>>>>>> FILE\n",
        "CREATE: src/a.py\n<<<<<<< FILE\nx = 1\n>>>>>>> FILE\n```",
    ):
        with pytest.raises(EditBlockError, match="code fence"):
            parse_edit_blocks(bad, existing_files={})

    unfenced = "CREATE: src/a.py\n<<<<<<< FILE\nx = 1\n>>>>>>> FILE\n"
    with caplog.at_level(logging.INFO, logger="asf.tools.edit_blocks"):
        cs = parse_edit_blocks(unfenced, existing_files={})
    assert "fenceStripped=True" not in caplog.text
    assert cs.changes[0].content == "x = 1\n"


def test_implement_and_fix_repair_prompts_include_four_backtick_hint():
    bad_impl = "CREATE: src/util.py\n<<<<<<< FILE\ndef add(a, b):\n    return a + b\n"
    good_impl = f"````text\n{GOOD_BLOCKS}````\n"
    impl_agent, impl_gw = _implement_agent(
        [_response(bad_impl), _response(good_impl)],
        _repo_with_calc(),
    )
    impl_result = impl_agent.execute(make_implement_request())
    assert impl_result.status == "SUCCESS"
    assert len(impl_gw.requests) == 2
    assert "four-backtick" in impl_gw.requests[1].messages[-1].content

    bad_fix = "FILE: src/calculator.py\n<<<<<<< SEARCH\nmissing\n=======\nx\n>>>>>>> REPLACE\n"
    good_fix = (
        "````text\n"
        "FILE: src/calculator.py\n"
        "<<<<<<< SEARCH\n"
        "    return a + b\n"
        "=======\n"
        "    return a + b  # fixed\n"
        ">>>>>>> REPLACE\n"
        "````\n"
    )
    fix_agent, fix_gw = _fix_agent([_response(bad_fix), _response(good_fix)])
    fix_result = fix_agent.execute(_fix_request())
    assert fix_result.status == "SUCCESS"
    assert len(fix_gw.requests) == 2
    assert "four-backtick" in fix_gw.requests[1].messages[-1].content


def test_create_on_empty_or_whitespace_file_becomes_modify_while_nonempty_still_fails():
    reply = (
        "````text\n"
        "CREATE: utils.py\n"
        "<<<<<<< FILE\n"
        "def add(a, b):\n"
        "    return a + b\n"
        ">>>>>>> FILE\n"
        "````\n"
    )
    for existing in ("", "\n", "   \t\n"):
        cs = parse_edit_blocks(reply, existing_files={"utils.py": existing})
        assert len(cs.changes) == 1
        assert cs.changes[0].path == "utils.py"
        assert cs.changes[0].operation == "modify"
        assert cs.changes[0].content == "def add(a, b):\n    return a + b\n"

    with pytest.raises(EditBlockError, match="already exists"):
        parse_edit_blocks(reply, existing_files={"utils.py": "x = 1\n"})

    repo = InMemoryRepository({"main": {"utils.py": ""}})
    impl_agent, _impl_gw = _implement_agent([_response(reply)], repo)
    impl_res = impl_agent.execute(make_implement_request(expected_files=["utils.py"]))
    assert impl_res.status == "SUCCESS"
    changes = impl_res.artifacts[0].content["changeSet"]["changes"]
    assert changes[0]["path"] == "utils.py"
    assert changes[0]["operation"] == "modify"
