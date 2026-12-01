"""Tests for new project default workspaceMode = 'auto' (T027)."""

from __future__ import annotations

from asf.configuration.project import (
    DEFAULT_WORKSPACE_MODE,
    NEW_PROJECT_WORKSPACE_MODE,
    workspace_mode_of,
)


def test_new_project_defaults_to_auto_while_explicit_profiles_keep_mode() -> None:
    assert NEW_PROJECT_WORKSPACE_MODE == "auto"
    assert DEFAULT_WORKSPACE_MODE == "auto"
    assert workspace_mode_of({}) == "auto"
    assert workspace_mode_of({"workspaceMode": "direct"}) == "direct"
    assert workspace_mode_of({"workspaceMode": "worktree"}) == "worktree"
