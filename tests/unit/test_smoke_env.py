"""Unit tests for the opt-in GitLab smoke test .env loader."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.integration._smoke_env import load_smoke_env, validate_smoke_vars


def test_smoke_env_loads_only_prefix_and_ignores_other_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ASF_SMOKE_GITLAB_URL", raising=False)
    monkeypatch.delenv("ASF_MARIADB_PASSWORD", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "ASF_MARIADB_PASSWORD=should-not-load\nASF_SMOKE_GITLAB_URL=http://gitlab.local/g/p\n",
        encoding="utf-8",
    )

    problems = load_smoke_env(env_file)
    assert problems == []
    assert os.environ.get("ASF_SMOKE_GITLAB_URL") == "http://gitlab.local/g/p"
    assert "ASF_MARIADB_PASSWORD" not in os.environ


def test_smoke_env_real_environment_wins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ASF_SMOKE_GITLAB_URL", "http://real-env.local/g/p")
    env_file = tmp_path / ".env"
    env_file.write_text("ASF_SMOKE_GITLAB_URL=http://from-file.local/g/p\n", encoding="utf-8")

    problems = load_smoke_env(env_file)
    assert problems == []
    assert os.environ.get("ASF_SMOKE_GITLAB_URL") == "http://real-env.local/g/p"


def test_smoke_env_strips_quotes_comments_and_spaces_around_equals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ASF_SMOKE_GITLAB_TOKEN", raising=False)
    monkeypatch.delenv("ASF_SMOKE_GITLAB_RO_TOKEN", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment line\n\n"
        "not_a_key_value_line\n"
        'ASF_SMOKE_GITLAB_TOKEN = "example-rw-token"\n'
        "ASF_SMOKE_GITLAB_RO_TOKEN = 'example-ro-token'\n",
        encoding="utf-8",
    )

    problems = load_smoke_env(env_file)
    assert problems == []
    assert os.environ.get("ASF_SMOKE_GITLAB_TOKEN") == "example-rw-token"
    assert os.environ.get("ASF_SMOKE_GITLAB_RO_TOKEN") == "example-ro-token"


def test_smoke_env_rejects_internal_whitespace_without_leaking_value(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ASF_SMOKE_GITLAB_TOKEN", raising=False)
    bad_val = "example-tok # accidental comment"
    env_file = tmp_path / ".env"
    env_file.write_text(f"ASF_SMOKE_GITLAB_TOKEN={bad_val}\n", encoding="utf-8")

    problems = load_smoke_env(env_file)
    assert len(problems) == 1
    assert "ASF_SMOKE_GITLAB_TOKEN" in problems[0]
    assert bad_val not in problems[0]
    assert "ASF_SMOKE_GITLAB_TOKEN" not in os.environ


def test_smoke_env_missing_file_is_not_an_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ASF_SMOKE_GITLAB_URL", raising=False)
    missing = tmp_path / ".env"
    assert load_smoke_env(missing) == []
    problems = validate_smoke_vars(("ASF_SMOKE_GITLAB_URL",), dotenv_path=missing)
    assert len(problems) == 1
    assert "ASF_SMOKE_GITLAB_URL" in problems[0]
