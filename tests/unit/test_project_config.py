from __future__ import annotations

import pytest
from pydantic import ValidationError

from asf.configuration.project import (
    ProjectProfile,
    default_workflow_profile_of,
    delivery_mode_of,
    syntax_gate_of,
)


def _base_profile(configuration: dict[str, object]) -> ProjectProfile:
    return ProjectProfile(
        id="sample",
        name="Sample",
        repository={"provider": "git"},
        technology={"backend": ["python"]},
        workflow="software-development",
        configuration=configuration,
    )


def test_syntax_gate_defaults_to_enforce_and_empty_excludes() -> None:
    profile = _base_profile({})
    cfg = syntax_gate_of(profile.configuration)
    assert cfg.mode == "enforce"
    assert cfg.exclude_paths == ()


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
def test_syntax_gate_accepts_valid_modes_and_exclude_paths(mode: str) -> None:
    profile = _base_profile(
        {"syntaxGate": {"mode": mode, "excludePaths": ["generated/**", "*.j2"]}}
    )
    cfg = syntax_gate_of(profile.configuration)
    assert cfg.mode == mode
    assert cfg.exclude_paths == ("generated/**", "*.j2")


@pytest.mark.parametrize(
    "bad_syntax_gate",
    [
        "enforce",
        {"mode": "unknown"},
        {"mode": "enforce", "extraKey": 1},
        {"mode": "enforce", "excludePaths": "not-a-list"},
    ],
    ids=["non-dict", "invalid-mode", "extra-key", "non-list-excludes"],
)
def test_syntax_gate_rejects_invalid_configuration(bad_syntax_gate: object) -> None:
    with pytest.raises((ValidationError, ValueError)):
        _base_profile({"syntaxGate": bad_syntax_gate})


def test_delivery_mode_and_default_workflow_profile_defaults() -> None:
    assert delivery_mode_of({}) is None
    assert default_workflow_profile_of({}) == "full"


@pytest.mark.parametrize("mode", ["pull-request", "merge-target", "direct-push"])
def test_delivery_mode_accepts_valid_values(mode: str) -> None:
    assert delivery_mode_of({"deliveryMode": mode}) == mode


def test_delivery_mode_rejects_invalid_value() -> None:
    with pytest.raises(ValueError, match="deliveryMode"):
        delivery_mode_of({"deliveryMode": "force-push"})


@pytest.mark.parametrize("profile", ["full", "quick", "quick-review"])
def test_default_workflow_profile_accepts_valid_values(profile: str) -> None:
    assert default_workflow_profile_of({"defaultWorkflowProfile": profile}) == profile


def test_default_workflow_profile_rejects_invalid_value() -> None:
    with pytest.raises(ValueError, match="defaultWorkflowProfile"):
        default_workflow_profile_of({"defaultWorkflowProfile": "turbo"})
