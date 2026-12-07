from __future__ import annotations

import statistics
import time

import pytest


@pytest.mark.parametrize(
    ("path", "content", "expect_error", "expected_line"),
    [
        ("ok.py", "def ok(x: int) -> int:\n    return x + 1\n", False, None),
        ("bad.py", "def f()\n    return 1\n", True, 1),
        ("ok.json", '{"a": 1, "b": [2, 3]}\n', False, None),
        ("bad.json", '{"a": 1,\n"b": }\n', True, 2),
        ("ok.yaml", "key: value\nlist:\n  - 1\n", False, None),
        ("ok.yml", "a: 1\nb: true\n", False, None),
        ("bad.yaml", "items:\n  - one\n  bad: [1, 2\n", True, 3),
        ("empty.py", "", False, None),
        ("spaces.py", "   \n\t\n", False, None),
        ("empty.yaml", "", False, None),
        ("spaces.yml", "  \n", False, None),
        ("empty.json", "", True, 1),
        ("spaces.json", "   \n", True, 2),
        ("multi_ok.yaml", "---\na: 1\n---\nb: 2\n", False, None),
        ("multi_bad.yaml", "---\na: 1\n---\nb: [1, 2\n", True, 4),
        # PEP 758 (Python 3.14+): unparenthesized multi-exception is SyntaxError on <=3.13
        ("future.py", "try:\n    pass\nexcept ValueError, TypeError:\n    pass\n", True, 3),
        ("ignored.tsx", "const x = <div>;\n", False, None),
        ("ignored.java", "class A { bad syntax\n", False, None),
        ("ignored.md", "# Heading\n", False, None),
        ("tmpl.py.j2", "def {{ name }}(): pass\n", False, None),
    ],
    ids=[
        "py-valid",
        "py-invalid",
        "json-valid",
        "json-invalid",
        "yaml-valid",
        "yml-valid",
        "yaml-invalid",
        "py-empty",
        "py-whitespace",
        "yaml-empty",
        "yml-whitespace",
        "json-empty",
        "json-whitespace",
        "yaml-multidoc-valid",
        "yaml-multidoc-invalid-doc2",
        "py-newer-syntax",
        "skip-tsx",
        "skip-java",
        "skip-md",
        "skip-py-j2",
    ],
)
def test_syntax_check_formats_and_edge_cases(
    path: str,
    content: str,
    expect_error: bool,
    expected_line: int | None,
) -> None:
    from asf.agents._shared.syntax_check import check_changeset_syntax

    diags = check_changeset_syntax({path: content})
    if not expect_error:
        assert diags == ()
        return
    assert len(diags) == 1
    assert diags[0].path == path
    assert expected_line is not None
    assert diags[0].line >= expected_line


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("tsconfig.json", '{\n  // comment\n  "compilerOptions": { "strict": true, },\n}\n'),
        ("apps/web/tsconfig.app.json", '{\n  /* block */\n  "extends": "./tsconfig.json",\n}\n'),
        ("jsconfig.json", '{\n  // jsconfig\n  "checkJs": true,\n}\n'),
        (".vscode/settings.json", '{\n  // editor\n  "editor.tabSize": 2,\n}\n'),
        ("bom_valid.json", '\ufeff{"ok": true}\n'),
        ("cfn_ref.yaml", "Bucket: !Ref MyBucket\n"),
        ("cfn_sub.yaml", "Name: !Sub '${AWS::StackName}-b'\n"),
        ("cfn_inc.yml", "Inc: !include base.yml\n"),
        (
            "templates/deployment.yaml",
            "apiVersion: apps/v1\nmetadata:\n  name: {{ .Values.name }}\n",
        ),
        ("charts/app/templates/service.yml", 'kind: Service\nname: {{ include "app.name" . }}\n'),
    ],
    ids=[
        "jsonc-tsconfig",
        "jsonc-tsconfig-app",
        "jsonc-jsconfig",
        "jsonc-vscode-settings",
        "json-utf8-bom",
        "yaml-custom-ref",
        "yaml-custom-sub",
        "yaml-custom-include",
        "helm-templates-root",
        "helm-templates-nested",
    ],
)
def test_false_positive_exclusions_pass(path: str, content: str) -> None:
    from asf.agents._shared.syntax_check import check_changeset_syntax

    assert check_changeset_syntax({path: content}) == ()


@pytest.mark.parametrize(
    ("tag_payload"),
    [
        "x: !!python/name:os.system\n",
        "x: !!python/module:os\n",
        "x: !!python/object:builtins.dict {}\n",
        "x: !!python/object/apply:os.system ['echo SHOULD_NOT_RUN']\n",
        "x: !!python/object/new:builtins.object []\n",
    ],
    ids=[
        "python-name",
        "python-module",
        "python-object",
        "python-object-apply",
        "python-object-new",
    ],
)
def test_yaml_rejects_python_tags(tag_payload: str) -> None:
    from asf.agents._shared.syntax_check import check_changeset_syntax

    diags = check_changeset_syntax({"danger.yaml": tag_payload})
    assert len(diags) == 1
    assert diags[0].path == "danger.yaml"
    assert diags[0].line >= 1


@pytest.mark.parametrize(
    ("path", "content", "expected_status"),
    [
        ("deep.py", "x = " + ("(" * 10_000) + "1" + (")" * 10_000), "syntax_error"),
        ("deep.json", ("[" * 10_000) + "1" + ("]" * 10_000), "syntax_error"),
        ("deep.yaml", ("[" * 10_000) + "1" + ("]" * 10_000), "skipped"),
        ("nul.py", "x = 1\x00\n", "syntax_error"),
        ("nul.json", '{"a": "\x00"}', "syntax_error"),
        ("nul.yaml", "a: \x00\n", "syntax_error"),
    ],
    ids=[
        "deep-nesting-py-10k",
        "deep-nesting-json-10k",
        "deep-nesting-yaml-10k",
        "nul-byte-py",
        "nul-byte-json",
        "nul-byte-yaml",
    ],
)
def test_parser_resource_and_value_errors_never_escape(
    path: str,
    content: str,
    expected_status: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from asf.agents._shared.syntax_check import inspect_changeset_syntax

    caplog.set_level("WARNING")
    result = inspect_changeset_syntax({path: content})
    assert result.status == expected_status
    if expected_status == "skipped":
        assert result.diagnostics == ()
        assert len(result.skipped) == 1
        assert result.skipped[0].path == path
        assert result.skipped[0].reason == "resource_limit"
        assert "resource_limit" in caplog.text
        return
    assert len(result.diagnostics) == 1
    assert result.diagnostics[0].path == path
    assert result.diagnostics[0].line >= 1
    assert result.diagnostics[0].message


def test_yaml_50k_nodes_valid_returns_ok() -> None:
    from asf.agents._shared.syntax_check import inspect_changeset_syntax

    lines = ["items:"] + [f"  - item_{i}" for i in range(50_000)]
    payload = "\n".join(lines) + "\n"
    result = inspect_changeset_syntax({"large_valid.yaml": payload})
    assert result.status == "ok"
    assert result.diagnostics == ()
    assert result.skipped == ()


def test_yaml_billion_laughs_returns_skipped_under_1s(caplog: pytest.LogCaptureFixture) -> None:
    from asf.agents._shared.syntax_check import inspect_changeset_syntax

    lines = ['a: &a ["lol","lol","lol","lol","lol","lol","lol","lol","lol"]']
    prev = "a"
    for idx in range(1, 10):
        name = f"l{idx}"
        refs = ",".join(f"*{prev}" for _ in range(9))
        lines.append(f"{name}: &{name} [{refs}]")
        prev = name
    payload = "\n".join(lines) + "\n"

    caplog.set_level("WARNING")
    t0 = time.perf_counter()
    result = inspect_changeset_syntax({"laughs.yaml": payload})
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0
    assert result.status == "skipped"
    assert result.diagnostics == ()
    assert len(result.skipped) == 1
    assert result.skipped[0].reason == "resource_limit"
    assert "resource_limit" in caplog.text


def test_yaml_memory_error_returns_skipped_and_logs_redacted_warning(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from asf.agents._shared import syntax_check

    def _raise_oom(_content: str) -> object:
        raise MemoryError("oom")

    monkeypatch.setattr(syntax_check, "check_yaml_syntax", _raise_oom)
    caplog.set_level("WARNING")
    secret_path = "ghp_123456789012345678901234567890123456/cfg.yaml"
    result = syntax_check.inspect_changeset_syntax({secret_path: "a: 1\n"})
    assert result.status == "skipped"
    assert result.diagnostics == ()
    assert len(result.skipped) == 1
    assert result.skipped[0].reason == "resource_limit"
    assert "ghp_123456789012345678901234567890123456" not in caplog.text
    assert "resource_limit" in caplog.text


def test_deterministic_sorting_and_missing_column_model() -> None:
    from asf.agents._shared.syntax_check import SyntaxDiagnostic, check_changeset_syntax

    diags = check_changeset_syntax(
        {
            "z_last.py": "def f()\n    return 1\n",
            "a_first.json": '{"a": 1,\n"b": }\n',
            "m_mid.yaml": "items:\n  - one\n  bad: [1, 2\n",
        }
    )
    assert [d.path for d in diags] == ["a_first.json", "m_mid.yaml", "z_last.py"]
    diag_no_col = SyntaxDiagnostic(path="x.yaml", line=2, column=None, message="bad yaml")
    assert diag_no_col.column is None


def test_syntax_check_median_latency_under_10ms_per_file() -> None:
    from asf.agents._shared.syntax_check import check_changeset_syntax

    sample = {
        "mod.py": "\n".join(f"def fn_{i}(x: int) -> int:\n    return x + {i}" for i in range(40)),
        "cfg.json": '{"items": [' + ", ".join(f'{{"id": {i}}}' for i in range(50)) + "]}",
        "pipe.yaml": "\n".join(f"step_{i}:\n  timeout: {i + 1}" for i in range(40)),
    }
    timings_ms: list[float] = []
    for _ in range(15):
        t0 = time.perf_counter()
        diags = check_changeset_syntax(sample)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert diags == ()
        timings_ms.append(elapsed_ms / len(sample))
    assert statistics.median(timings_ms) < 10.0


def test_build_context_windows_caps_omits_and_redacts() -> None:
    from asf.agents._shared.syntax_check import (
        WindowLimits,
        build_context_windows,
        check_changeset_syntax,
    )

    files = {
        f"f{i}.py": (
            f"# token=ghp_123456789012345678901234567890123456\ndef f{i}()\n    return {i}\n"
        )
        for i in range(7)
    }
    diags = check_changeset_syntax(files)
    assert len(diags) == 7

    ctx = build_context_windows(diags, files, WindowLimits(max_diagnostics=5, max_chars=4000))
    assert len(ctx.windows) == 5
    assert ctx.omitted_count == 2
    assert "2 other errors omitted" in ctx.rendered_prompt_block
    assert "ghp_123456789012345678901234567890123456" not in ctx.rendered_prompt_block
    assert "read-only" in ctx.rendered_prompt_block.lower()
    assert "do not copy" in ctx.rendered_prompt_block.lower()

    tight = build_context_windows(diags, files, WindowLimits(max_diagnostics=5, max_chars=300))
    assert len(tight.rendered_prompt_block) <= 300 or len(tight.windows) <= 1
    assert tight.omitted_count >= 2


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("cfg.yaml", "token: [ghp_123456789012345678901234567890123456\n"),
        ("cfg.json", '{"token": "ghp_123456789012345678901234567890123456"'),
    ],
    ids=["yaml-secret-on-error-line", "json-secret-on-error-line"],
)
def test_syntax_diagnostic_message_redacts_secret_on_error_line(
    path: str,
    content: str,
) -> None:
    from asf.agents._shared.syntax_check import check_changeset_syntax

    diags = check_changeset_syntax({path: content})
    assert len(diags) == 1
    assert "ghp_123456789012345678901234567890123456" not in diags[0].message


def test_syntax_check_never_invokes_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    import subprocess

    from asf.agents._shared.syntax_check import check_changeset_syntax

    def _forbid(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("subprocess/os.system must never be called by syntax_check")

    monkeypatch.setattr(subprocess, "run", _forbid)
    monkeypatch.setattr(subprocess, "Popen", _forbid)
    monkeypatch.setattr(os, "system", _forbid)

    diags = check_changeset_syntax(
        {
            "ok.py": "x = 1\n",
            "bad.py": "def f()\n",
            "ok.json": '{"a": 1}\n',
            "bad.json": '{"a": ',
            "ok.yaml": "a: 1\n",
            "bad.yaml": "a: [1\n",
        }
    )
    assert [d.path for d in diags] == ["bad.json", "bad.py", "bad.yaml"]


@pytest.mark.parametrize(
    "path",
    ["templates/a.yaml", "chart/templates/a.yaml"],
    ids=["root-templates-dir", "nested-templates-dir"],
)
def test_helm_templates_root_and_nested_currently_skipped(path: str) -> None:
    from asf.agents._shared.syntax_check import inspect_changeset_syntax

    result = inspect_changeset_syntax({path: "broken: [1\n"})
    assert result.status == "ok"
    assert result.diagnostics == ()
