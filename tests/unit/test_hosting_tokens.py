"""Unit tests for per-project hosting token storage hardening."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from asf.api.hosting_tokens import HostingTokens


def test_hosting_tokens_hardens_file_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_file = tmp_path / "hosting_tokens.json"
    store = HostingTokens(token_file)
    store.set("proj-1", "example-token-value-9876")

    assert token_file.is_file()
    if os.name == "posix":
        mode = stat.S_IMODE(token_file.stat().st_mode)
        assert mode == 0o600
    else:
        assert store.applies_owner_only_acl is True


def test_hosting_tokens_hint_and_errors_never_expose_secret(tmp_path: Path) -> None:
    token_file = tmp_path / "hosting_tokens.json"
    store = HostingTokens(token_file)
    secret = "example-token-value-9876"
    store.set("proj-1", secret)

    assert store.hint("proj-1") == "…9876"
    assert secret not in (store.hint("proj-1") or "")

    with pytest.raises(ValueError) as exc_info:
        store.set("proj-1", "   ")
    assert secret not in str(exc_info.value)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACL check")
def test_hosting_tokens_windows_acl_applied(tmp_path: Path) -> None:
    token_file = tmp_path / "hosting_tokens.json"
    store = HostingTokens(token_file)
    store.set("proj-1", "example-token-value-9876")

    assert store.applies_owner_only_acl is True
    assert HostingTokens(token_file).applies_owner_only_acl is True
