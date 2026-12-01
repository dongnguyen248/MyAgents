"""Tests for centralized constants package and env overrides."""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

from asf.common import constants
from asf.common.constants import limits, llm


def test_limits_are_positive_and_consistent() -> None:
    assert limits.MAX_SPEC_INPUT_CHARS == 200_000
    assert limits.MAX_PLAN_INPUT_CHARS == 200_000
    assert limits.MAX_TASK_INPUT_CHARS == 200_000
    assert limits.MAX_IMPLEMENT_INPUT_CHARS == 500_000
    assert limits.MAX_IMPLEMENT_OUTPUT_CHARS == 1_000_000
    assert limits.MAX_IMPLEMENT_OUTPUT_CHARS >= limits.MAX_IMPLEMENT_INPUT_CHARS
    assert limits.MAX_TASK_REPLY_OUTPUT_CHARS >= limits.MAX_TASK_OUTPUT_CHARS
    assert llm.DEFAULT_MAX_OUTPUT_TOKENS == 16_384
    assert (
        llm.MIN_LLM_TIMEOUT_SECONDS
        < llm.MIN_CONVERSATIONAL_TIMEOUT_SECONDS
        < llm.MAX_LLM_TIMEOUT_SECONDS
    )
    assert constants.ARTIFACT_SPEC == "SPEC"
    assert constants.ERR_VALIDATION_FAILED == "VALIDATION_FAILED"


def test_env_overrides_for_limits_and_max_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASF_MAX_PLAN_INPUT_CHARS", "250000")
    monkeypatch.setenv("ASF_DEFAULT_MAX_TOKENS", "32768")
    try:
        importlib.reload(limits)
        importlib.reload(llm)
        assert limits.MAX_PLAN_INPUT_CHARS == 250_000
        assert llm.DEFAULT_MAX_OUTPUT_TOKENS == 32_768
    finally:
        monkeypatch.delenv("ASF_MAX_PLAN_INPUT_CHARS", raising=False)
        monkeypatch.delenv("ASF_DEFAULT_MAX_TOKENS", raising=False)
        importlib.reload(limits)
        importlib.reload(llm)


def test_centralized_constants_not_rehardcoded_in_src() -> None:
    forbidden = re.compile(
        r"^(?:MAX_PLAN_CHARS|MAX_TASK_CHARS|MAX_CODE_REPLY_CHARS|DEFAULT_MAX_TOKENS)\s*(?::\s*\w+\s*)?=\s*\d+",
        re.MULTILINE,
    )
    src_root = Path(__file__).resolve().parents[2] / "src" / "asf"
    for path in src_root.rglob("*.py"):
        if "common" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        assert not forbidden.search(text), f"Hardcoded constant found in {path}"
