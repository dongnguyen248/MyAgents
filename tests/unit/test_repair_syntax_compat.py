from __future__ import annotations

import pytest

from asf.agents._shared.codegen import validate_changeset
from asf.agents._shared.repair import (
    CodeGenerationCall,
    RepairableOutputError,
    run_code_generation,
    summarize_validation_issues,
)
from asf.agents.base import AgentExecutionError
from asf.contracts.models import ModelMessage, ModelRequest, ModelResponse, ModelUsage
from asf.models.fake import ScriptedModelGateway
from asf.tools.changeset import ChangeSet
from asf.tools.edit_blocks import parse_edit_blocks
from asf.tools.fake import InMemoryRepository


def test_summarize_validation_issues_formats_syntax_issues_and_redacts() -> None:
    secret = "ghp_123456789012345678901234567890123456"
    summary = summarize_validation_issues(
        {
            "syntaxIssues": [
                {"path": "a.py", "line": 3, "column": 8, "message": f"bad {secret}"},
                {"path": "b.yaml", "line": 2, "column": None, "message": "indent error"},
            ]
        }
    )
    assert "a.py:3:8" in summary
    assert "b.yaml:2" in summary
    assert secret not in summary
    assert "[REDACTED]" in summary


def test_syntax_errors_use_dedicated_repair_budget_without_consuming_repairs() -> None:
    repo = InMemoryRepository()

    def _parse(resp: ModelResponse) -> ChangeSet:
        cs = parse_edit_blocks(resp.content, existing_files={}, expected_files=["a.py"])
        issues = validate_changeset(cs, ["a.py"], "HEAD", repo)
        if issues:
            raise RepairableOutputError(
                "Model response has invalid change set",
                model_message=summarize_validation_issues(issues),
                details=issues,
            )
        return cs

    bad = "CREATE: a.py\n<<<<<<< FILE\ndef f()\n    return 1\n>>>>>>> FILE"
    good = "CREATE: a.py\n<<<<<<< FILE\ndef f():\n    return 1\n>>>>>>> FILE"
    req = ModelRequest(messages=[ModelMessage(role="user", content="create a.py")])
    gw = ScriptedModelGateway(
        [
            ModelResponse(
                content=bad,
                model="fake",
                finish_reason="stop",
                usage=ModelUsage(prompt_tokens=1, completion_tokens=1),
            ),
            ModelResponse(
                content=good,
                model="fake",
                finish_reason="stop",
                usage=ModelUsage(prompt_tokens=1, completion_tokens=1),
            ),
        ]
    )
    cs, _usage, repairs = run_code_generation(
        CodeGenerationCall(
            gateway=gw,
            request=req,
            parse=_parse,
            repair_attempts=1,
            format_name="edit blocks",
        )
    )
    assert repairs == 0
    assert cs.changes[0].content == "def f():\n    return 1\n"

    bad_resp = ModelResponse(
        content=bad,
        model="fake",
        finish_reason="stop",
        usage=ModelUsage(prompt_tokens=1, completion_tokens=1),
    )
    gw_fail = ScriptedModelGateway([bad_resp, bad_resp])
    with pytest.raises(AgentExecutionError) as exc_info:
        run_code_generation(
            CodeGenerationCall(
                gateway=gw_fail,
                request=req,
                parse=_parse,
                repair_attempts=0,
                format_name="edit blocks",
            )
        )
    assert "syntaxIssues" in exc_info.value.details
    assert "a.py:1:" in exc_info.value.message or "invalid change set" in exc_info.value.message
