from __future__ import annotations

import logging

import pytest

from asf.agents._shared.codegen import validate_changeset
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.fake import InMemoryRepository


def test_validate_changeset_unchanged_when_valid_and_no_syntax_errors() -> None:
    repo = InMemoryRepository({"HEAD": {"src/mod.py": "x = 1\n", "src/old.py": "def broken(\n"}})
    cs = ChangeSet(
        changes=(
            FileChange(path="src/mod.py", operation="modify", content="x = 2\n"),
            FileChange(path="src/new.json", operation="create", content='{"ok": true}\n'),
            FileChange(path="src/old.py", operation="delete", content=None),
        )
    )
    assert (
        validate_changeset(cs, ["src/mod.py", "src/new.json", "src/old.py"], "HEAD", repo) is None
    )


def test_validate_changeset_adds_syntax_issues_and_is_pure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = InMemoryRepository({"HEAD": {"src/mod.py": "x = 1\n"}})
    cs = ChangeSet(
        changes=(
            FileChange(path="src/mod.py", operation="modify", content="def f()\n    return 1\n"),
            FileChange(path="src/bad.json", operation="create", content='{"a": }'),
        )
    )
    caplog.set_level(logging.DEBUG)
    issues = validate_changeset(cs, ["src/mod.py", "src/bad.json"], "HEAD", repo)
    assert issues is not None
    assert "syntaxIssues" in issues
    paths = [item["path"] for item in issues["syntaxIssues"]]
    assert paths == ["src/bad.json", "src/mod.py"]
    assert caplog.records == []


def test_validate_changeset_skipped_resource_limit_does_not_add_syntax_issues() -> None:
    lines = ['a: &a ["lol","lol","lol","lol","lol","lol","lol","lol","lol"]']
    prev = "a"
    for idx in range(1, 10):
        name = f"l{idx}"
        refs = ",".join(f"*{prev}" for _ in range(9))
        lines.append(f"{name}: &{name} [{refs}]")
        prev = name
    payload = "\n".join(lines) + "\n"

    repo = InMemoryRepository()
    cs = ChangeSet(changes=(FileChange(path="laughs.yaml", operation="create", content=payload),))
    issues = validate_changeset(cs, ["laughs.yaml"], "HEAD", repo)
    assert issues is None


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
def test_validate_changeset_syntax_gate_modes_and_exclude_paths(
    mode: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from asf.agents._shared.codegen import (
        ValidationOptions,
        observe_syntax_gate,
        validate_changeset_with_options,
    )
    from asf.agents._shared.syntax_check import SyntaxGateConfig

    repo = InMemoryRepository()
    secret = "ghp_123456789012345678901234567890123456"
    bad_cs = ChangeSet(
        changes=(
            FileChange(
                path="src/bad.py",
                operation="create",
                content=f"# {secret}\ndef f()\n    return 1\n",
            ),
            FileChange(
                path="generated/ignored.py",
                operation="create",
                content="def broken(\n",
            ),
        )
    )
    cfg = SyntaxGateConfig(mode=mode, exclude_paths=("generated/**",))
    opts = ValidationOptions(
        expected_files=("src/bad.py", "generated/ignored.py"),
        ref="HEAD",
        repository=repo,
        syntax_gate=cfg,
    )
    caplog.set_level(logging.INFO)
    issues = validate_changeset_with_options(bad_cs, opts)

    if mode in ("off", "observe"):
        assert issues is None
    else:
        assert issues is not None
        assert [i["path"] for i in issues["syntaxIssues"]] == ["src/bad.py"]

    if mode == "observe":
        observed = observe_syntax_gate(bad_cs, cfg)
        assert observed.status == "syntax_error"
        assert [d.path for d in observed.diagnostics] == ["src/bad.py"]
        assert secret not in caplog.text
        assert "src/bad.py" in caplog.text
