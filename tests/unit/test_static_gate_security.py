from __future__ import annotations

from pathlib import Path

import pytest

from asf.orchestrator.static_gate import (
    StaticCheckSpec,
    StaticGateConfig,
    StaticViolation,
    build_safe_check_argv,
    find_protected_config_changes,
    validate_static_check_command,
)
from asf.orchestrator.static_gate_parser import classify_and_parse_output
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.ports import CommandResult, CommandSpec

_FAKE_SECRET = "ghp_123456789012345678901234567890123456"
_FAKE_PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIEowIBAAKCAQEA0Z3VS5JJcds3xfn/ygWyF8PbnGy0AHB7M\n"
    "-----END RSA PRIVATE KEY-----"
)


@pytest.mark.parametrize(
    "bad_path",
    [
        "-x",
        "--config=evil.toml",
        "../x.py",
        "/etc/passwd",
        "C:\\evil.py",
        "a.py; rm -rf /",
    ],
    ids=[
        "leading-dash",
        "config-flag-injection",
        "parent-traversal",
        "absolute-posix",
        "windows-drive",
        "shell-metachar",
    ],
)
def test_safe_check_argv_rejects_dangerous_paths(tmp_path: Path, bad_path: str) -> None:
    cmd = CommandSpec(argv=("ruff", "check", "{files}"))
    with pytest.raises(ValueError):
        build_safe_check_argv(cmd, [bad_path], workspace_root=tmp_path)


def test_safe_check_argv_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside_secret.py"
    link_path = tmp_path / "escape.py"
    try:
        link_path.symlink_to(outside)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this host")
    cmd = CommandSpec(argv=("ruff", "check", "{files}"))
    with pytest.raises(ValueError):
        build_safe_check_argv(cmd, ["escape.py"], workspace_root=tmp_path)


def test_safe_check_argv_rejects_intermediate_dir_symlink_escape(tmp_path: Path) -> None:
    outside_dir = tmp_path.parent / "outside_dir"
    outside_dir.mkdir(exist_ok=True)
    link_dir = tmp_path / "linked_sub"
    try:
        link_dir.symlink_to(outside_dir, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this host")
    cmd = CommandSpec(argv=("ruff", "check", "{files}"))
    with pytest.raises(ValueError):
        build_safe_check_argv(cmd, ["linked_sub/file.py"], workspace_root=tmp_path)


@pytest.mark.parametrize(
    "bad_path",
    ["src/a\x00b.py", "src/a\nb.py", "src/a\x1fb.py"],
    ids=["nul-byte", "newline-ctrl", "unit-separator-ctrl"],
)
def test_safe_check_argv_rejects_control_chars_and_nul(
    tmp_path: Path,
    bad_path: str,
) -> None:
    cmd = CommandSpec(argv=("ruff", "check", "{files}"))
    with pytest.raises(ValueError):
        build_safe_check_argv(cmd, [bad_path], workspace_root=tmp_path)


def test_safe_check_argv_fails_closed_when_validate_relative_path_returns_unexpected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cmd = CommandSpec(argv=("ruff", "check", "{files}"))
    monkeypatch.setattr("asf.orchestrator.static_gate.validate_relative_path", lambda _p: [])
    with pytest.raises(ValueError):
        build_safe_check_argv(cmd, ["../escape.py"], workspace_root=tmp_path)
    monkeypatch.setattr("asf.orchestrator.static_gate.validate_relative_path", lambda _p: None)
    with pytest.raises(ValueError):
        build_safe_check_argv(cmd, ["src/ok.py"], workspace_root=tmp_path)


def test_safe_check_argv_uses_double_dash_list_and_bans_autofix(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("y = 2\n", encoding="utf-8")
    cmd = CommandSpec(argv=("ruff", "check", "--output-format=concise", "{files}"))
    argv = build_safe_check_argv(cmd, ["src/a.py", "src/b.py"], workspace_root=tmp_path)
    assert isinstance(argv, (list, tuple))
    assert not isinstance(argv, str)
    sep_idx = list(argv).index("--")
    assert list(argv)[sep_idx + 1 :] == ["src/a.py", "src/b.py"]


@pytest.mark.parametrize(
    "flag",
    ["--fix", "--write", "--in-place", "-i", "--unsafe-fixes"],
    ids=["fix", "write", "in-place", "short-i", "unsafe-fixes"],
)
def test_validate_static_check_command_rejects_autofix_flags(flag: str) -> None:
    with pytest.raises(ValueError):
        validate_static_check_command(CommandSpec(argv=("ruff", "check", flag)))


@pytest.mark.parametrize(
    ("secret_payload", "raw_stdout"),
    [
        (_FAKE_SECRET, f"src/a.py:1:1: E999 leaked {_FAKE_SECRET}\n"),
        (_FAKE_SECRET, f"unparseable tail containing {_FAKE_SECRET}\n"),
        (_FAKE_PEM, f"unparseable tail containing\n{_FAKE_PEM}\n"),
    ],
    ids=["token-in-violation", "token-in-tail", "pem-multiline-in-tail"],
)
def test_static_gate_redacts_secrets_across_findings_and_tail(
    secret_payload: str,
    raw_stdout: str,
) -> None:
    spec = StaticCheckSpec(name="ruff", command=CommandSpec(argv=("ruff", "check")))
    outcome = classify_and_parse_output(
        spec,
        CommandResult(exit_code=1, stdout=raw_stdout, stderr="", duration_ms=5),
    )
    assert secret_payload not in outcome.tail
    for v in outcome.violations:
        assert isinstance(v, StaticViolation)
        assert secret_payload not in v.message


@pytest.mark.parametrize(
    "tamper_path",
    [
        "pyproject.toml",
        "ruff.toml",
        "mypy.ini",
        ".code-structure-baseline.json",
        "projects/sample-project.yaml",
        "scripts/custom_check.py",
        "package.json",
        "tsconfig.json",
        ".eslintrc.json",
        "custom-extra.toml",
    ],
    ids=[
        "pyproject",
        "ruff-toml",
        "mypy-ini",
        "structure-baseline",
        "project-yaml",
        "referenced-script",
        "npm-package-json",
        "tsc-tsconfig",
        "eslint-config",
        "project-added-config",
    ],
)
def test_detect_protected_config_tamper_blocks_defaults_and_referenced_files(
    tamper_path: str,
) -> None:
    cfg = StaticGateConfig(
        mode="enforce",
        checks=(
            StaticCheckSpec("custom", CommandSpec(argv=("python", "scripts/custom_check.py"))),
            StaticCheckSpec("js", CommandSpec(argv=("npm", "run", "lint"))),
            StaticCheckSpec("ts", CommandSpec(argv=("npx", "tsc", "--noEmit"))),
            StaticCheckSpec("eslint", CommandSpec(argv=("npx", "eslint", "."))),
        ),
        protected_config_paths=("custom-extra.toml",),
    )
    cs = ChangeSet(changes=[FileChange(path=tamper_path, operation="modify", content="x\n")])
    hits = find_protected_config_changes(cs, cfg)
    assert tamper_path in hits


def test_protected_config_paths_cannot_shrink_defaults() -> None:
    cfg = StaticGateConfig(
        mode="enforce",
        checks=(StaticCheckSpec("ruff", CommandSpec(argv=("ruff", "check"))),),
        protected_config_paths=("!pyproject.toml",),
    )
    cs = ChangeSet(changes=[FileChange(path="pyproject.toml", operation="modify", content="x\n")])
    hits = find_protected_config_changes(cs, cfg)
    assert "pyproject.toml" in hits


@pytest.mark.parametrize(
    ("argv", "tamper_path"),
    [
        (("npx", "tsc", "--noEmit"), "tsconfig.base.json"),
        (("npx", "eslint", "."), "eslint.config.mjs"),
        (("uv", "run", "ruff", "check"), ".ruff.toml"),
        (("python", "-m", "mypy", "src"), ".mypy.ini"),
        (("python", "-m", "mypy", "src"), "setup.cfg"),
    ],
    ids=[
        "tsc-hidden-tsconfig",
        "eslint-hidden-config-mjs",
        "ruff-hidden-dot-ruff-toml",
        "mypy-hidden-dot-mypy-ini",
        "mypy-hidden-setup-cfg",
    ],
)
def test_detect_protected_config_tamper_covers_implicit_tool_configs(
    argv: tuple[str, ...],
    tamper_path: str,
) -> None:
    cfg = StaticGateConfig(
        mode="enforce",
        checks=(StaticCheckSpec("tool", CommandSpec(argv=argv)),),
    )
    cs = ChangeSet(changes=[FileChange(path=tamper_path, operation="modify", content="x\n")])
    hits = find_protected_config_changes(cs, cfg)
    assert tamper_path in hits
