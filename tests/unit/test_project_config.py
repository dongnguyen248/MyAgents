from __future__ import annotations

import pytest
from pydantic import ValidationError

from asf.configuration.project import ProjectProfile, syntax_gate_of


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
