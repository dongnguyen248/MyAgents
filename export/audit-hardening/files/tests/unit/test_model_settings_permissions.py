"""Credential files stay owner-only: the model settings key and hosting tokens."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from asf.api.hosting_tokens import HostingTokens
from asf.api.model_settings import ModelSettings
from asf.common import private_file
from asf.common.private_file import PRIVATE_FILE_MODE, write_private_text

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX file modes only")

KEY_VALUE = "sk-test-value-0001"
HOSTING_VALUE = "glpat-test-value-0002"
GROUP_OTHER_BITS = 0o077
PAYLOAD = {"provider": "gemini", "model": "gemini-x", "apiKey": KEY_VALUE}


def mode_of(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_a_new_settings_file_is_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "model-settings.json"
    settings = ModelSettings(path)

    settings.update(PAYLOAD)

    assert mode_of(path) == PRIVATE_FILE_MODE
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["apiKey"] == KEY_VALUE
    assert stored["provider"] == "gemini"
    assert settings.public()["keyConfigured"] is True
    assert KEY_VALUE not in json.dumps(settings.public())


def test_a_world_readable_file_is_tightened_on_load(tmp_path: Path) -> None:
    path = tmp_path / "model-settings.json"
    path.write_text(json.dumps(PAYLOAD), encoding="utf-8")
    path.chmod(0o644)

    settings = ModelSettings(path)

    assert mode_of(path) == PRIVATE_FILE_MODE
    assert settings.public()["keyConfigured"] is True
    assert json.loads(path.read_text(encoding="utf-8"))["apiKey"] == KEY_VALUE
    assert mode_of(path) & GROUP_OTHER_BITS == 0


def test_saving_over_a_loose_file_tightens_it(tmp_path: Path) -> None:
    path = tmp_path / "model-settings.json"
    seed = {"provider": "scripted", "model": "", "apiKey": ""}
    path.write_text(json.dumps(seed), encoding="utf-8")
    path.chmod(0o644)

    ModelSettings(path).update(PAYLOAD)

    assert mode_of(path) == PRIVATE_FILE_MODE
    assert json.loads(path.read_text(encoding="utf-8"))["apiKey"] == KEY_VALUE


def test_write_private_text_replaces_content_and_mode(tmp_path: Path) -> None:
    path = tmp_path / "secret.txt"
    path.write_text("old", encoding="utf-8")
    path.chmod(0o644)

    write_private_text(path, "new")

    assert path.read_text(encoding="utf-8") == "new"
    assert mode_of(path) == PRIVATE_FILE_MODE


def test_hosting_tokens_keep_their_owner_only_file(tmp_path: Path) -> None:
    path = tmp_path / "hosting-tokens.json"
    store = HostingTokens(path)

    store.set("proj-1", HOSTING_VALUE)

    assert mode_of(path) == PRIVATE_FILE_MODE
    assert store.applies_owner_only_acl is True
    assert HostingTokens(path).get("proj-1") == HOSTING_VALUE


def test_a_read_only_data_dir_logs_once_and_still_loads(tmp_path: Path, monkeypatch, caplog):
    """Loading settings must survive a read-only data directory (F-12 follow-up).

    The credential file cannot be tightened, which is worth one warning — but
    not a failed start, and not a warning per reload.
    """
    path = tmp_path / "model-settings.json"
    path.write_text(json.dumps(PAYLOAD), encoding="utf-8")
    path.chmod(0o644)
    monkeypatch.setattr(private_file, "_warned_paths", set())

    def _read_only_chmod(*args: object, **kwargs: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(private_file.os, "chmod", _read_only_chmod)

    with caplog.at_level("WARNING", logger="asf.common.private_file"):
        first = ModelSettings(path)
        second = ModelSettings(path)

    assert first.public()["keyConfigured"] is True
    assert second.public()["keyConfigured"] is True
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "model-settings.json" in warnings[0].getMessage()
    assert KEY_VALUE not in warnings[0].getMessage()
    assert mode_of(path) == 0o644  # left exactly as it was
