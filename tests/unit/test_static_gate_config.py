from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError

import asf.configuration.project as project_cfg
from asf.configuration.project import ProjectProfile


def _base_profile(configuration: dict[str, object]) -> ProjectProfile:
    return ProjectProfile(
        id="sample",
        name="Sample",
        repository={"provider": "git"},
        technology={"backend": ["python"]},
        workflow="software-development",
        configuration=configuration,
    )


def _get_static_gate_of():
    fn = getattr(project_cfg, "static_gate_of", None)
    assert fn is not None, "static_gate_of is not implemented in asf.configuration.project"
    return fn


def test_static_gate_absent_static_checks_is_off() -> None:
    static_gate_of = _get_static_gate_of()
    profile = _base_profile({})
    cfg = static_gate_of(profile.configuration)
    assert cfg.mode == "off"
    assert cfg.checks == ()


def test_static_checks_declared_without_mode_defaults_to_observe() -> None:
    static_gate_of = _get_static_gate_of()
    profile = _base_profile(
        {
            "staticChecks": [
                {"name": "ruff", "argv": ["ruff", "check", "{files}"]},
            ]
        }
    )
    cfg = static_gate_of(profile.configuration)
    assert cfg.mode == "observe"
    assert len(cfg.checks) == 1
    assert cfg.checks[0].name == "ruff"
    assert cfg.checks[0].violation_exit_codes == (1,)


def test_static_checks_explicit_violation_exit_codes_and_protected_configs() -> None:
    static_gate_of = _get_static_gate_of()
    profile = _base_profile(
        {
            "staticGate": {
                "mode": "enforce",
                "excludePaths": ["generated/**"],
                "protectedConfigPaths": ["custom-lint.toml"],
                "totalTimeoutSeconds": 90,
            },
            "staticChecks": [
                {
                    "name": "typecheck",
                    "argv": ["npx", "tsc", "--noEmit"],
                    "fileScoped": False,
                    "violationExitCodes": [1, 2],
                    "timeoutSeconds": 45,
                }
            ],
        }
    )
    cfg = static_gate_of(profile.configuration)
    assert cfg.mode == "enforce"
    assert cfg.exclude_paths == ("generated/**",)
    assert cfg.protected_config_paths == ("custom-lint.toml",)
    assert cfg.total_timeout_seconds == 90
    assert cfg.checks[0].violation_exit_codes == (1, 2)
    assert cfg.checks[0].file_scoped is False


@pytest.mark.parametrize(
    "flag",
    ["--fix", "--write", "--in-place", "-i", "--unsafe-fixes"],
    ids=["fix", "write", "in-place", "short-i", "unsafe-fixes"],
)
def test_static_checks_rejects_autofix_flags(flag: str) -> None:
    with pytest.raises((ValidationError, ValueError)):
        _base_profile(
            {
                "staticChecks": [
                    {"name": "ruff", "argv": ["ruff", "check", flag, "{files}"]},
                ]
            }
        )


@pytest.mark.parametrize(
    "argv",
    [
        ["ruff", "format", "{files}"],
        ["prettier", "--write", "{files}"],
    ],
    ids=["ruff-format-no-check", "prettier-write"],
)
def test_static_checks_warns_on_write_capable_formatter(
    argv: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        _base_profile({"staticChecks": [{"name": "fmt", "argv": argv}]})
    assert any(rec.levelno >= logging.WARNING for rec in caplog.records)


@pytest.mark.parametrize(
    "bad_config",
    [
        {"staticGate": "enforce"},
        {"staticGate": {"mode": "invalid"}},
        {"staticGate": {"mode": "observe", "unknownKey": 1}},
        {"staticGate": {"totalTimeoutSeconds": 1}},
        {"staticChecks": "not-a-list"},
        {"staticChecks": [{"name": "ruff"}]},
    ],
    ids=[
        "non-dict-gate",
        "invalid-mode",
        "extra-gate-key",
        "timeout-below-min",
        "non-list-checks",
        "missing-argv",
    ],
)
def test_static_gate_rejects_invalid_shapes(bad_config: dict[str, object]) -> None:
    with pytest.raises((ValidationError, ValueError)):
        _base_profile(bad_config)


def test_protected_config_paths_cannot_shrink_defaults_in_config() -> None:
    static_gate_of = _get_static_gate_of()
    try:
        profile = _base_profile(
            {
                "staticGate": {"protectedConfigPaths": ["!pyproject.toml"]},
                "staticChecks": [{"name": "ruff", "argv": ["ruff", "check"]}],
            }
        )
    except (ValidationError, ValueError):
        return
    cfg = static_gate_of(profile.configuration)
    assert "!pyproject.toml" not in cfg.protected_config_paths
