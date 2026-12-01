"""Per-project hosting access tokens, managed from the dashboard.

Each project can carry its own GitLab/GitHub token (different projects
live on different instances with different credentials), entered in the
project form. The token itself is stored ONLY here — a JSON file beside
the run database — never in the project profile: profiles are
user-editable YAML, persisted by the project hooks, echoed in views and
safe to share, so a secret must not ride along in them.

Reads and writes go through this store; the API surface exposes only
whether a token is configured plus a last-4 hint, mirroring the model
provider settings. Resolution order for a run's CI steps: the stored
per-project token wins; the profile's environment variable
(``repository.tokenEnv``, default ``ASF_GITLAB_TOKEN`` /
``ASF_GITHUB_TOKEN``) remains the fallback.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
from pathlib import Path

_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_SDDL_REVISION_1 = 1
_OWNER_ONLY_SDDL = "D:P(A;;FA;;;OW)"
_POSIX_OWNER_RW = 0o600


def _apply_dacl(advapi32: object, path: Path, sd_ptr: ctypes.c_void_p) -> bool:
    dacl_ptr = ctypes.c_void_p()
    present = ctypes.c_int()
    defaulted = ctypes.c_int()
    if not advapi32.GetSecurityDescriptorDacl(  # type: ignore[attr-defined]
        sd_ptr, ctypes.byref(present), ctypes.byref(dacl_ptr), ctypes.byref(defaulted)
    ):
        return False
    flags = _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION
    status = advapi32.SetNamedSecurityInfoW(  # type: ignore[attr-defined]
        str(path), _SE_FILE_OBJECT, flags, None, None, dacl_ptr, None
    )
    return bool(status == 0)


def _harden_windows_acl(path: Path) -> bool:
    if sys.platform != "win32":
        return False
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False
    advapi32 = windll.advapi32
    sd_ptr = ctypes.c_void_p()
    ok = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        _OWNER_ONLY_SDDL, _SDDL_REVISION_1, ctypes.byref(sd_ptr), None
    )
    if not ok:
        return False
    try:
        return _apply_dacl(advapi32, path, sd_ptr)
    finally:
        windll.kernel32.LocalFree(sd_ptr)


def _harden_permissions(path: Path) -> bool:
    """Restrict token file access to the current user."""
    if os.name == "posix":
        os.chmod(path, _POSIX_OWNER_RW)
        return True
    if sys.platform == "win32":
        return _harden_windows_acl(path)
    return False


def _write_private_text(path: Path, content: str) -> None:
    if os.name == "posix":
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(path, flags, _POSIX_OWNER_RW)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        return
    path.write_text(content, encoding="utf-8")


class HostingTokens:
    """Project-id -> access token map, persisted when given a path."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._tokens: dict[str, str] = {}
        self._owner_only_acl = False
        if path is not None and path.is_file():
            try:
                stored = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                stored = None
            if isinstance(stored, dict):
                self._tokens = {
                    str(project_id): token
                    for project_id, token in stored.items()
                    if isinstance(token, str) and token
                }
            self._owner_only_acl = _harden_permissions(path)

    @property
    def applies_owner_only_acl(self) -> bool:
        return self._owner_only_acl

    def get(self, project_id: str) -> str | None:
        with self._lock:
            return self._tokens.get(project_id)

    def hint(self, project_id: str) -> str | None:
        """A last-4 hint for display (``"…ab12"``), never the token."""
        token = self.get(project_id)
        if not token:
            return None
        return f"…{token[-4:]}" if len(token) >= 4 else "…"

    def set(self, project_id: str, token: str) -> None:
        token = token.strip()
        if not token:
            raise ValueError("Hosting token must not be blank")
        with self._lock:
            self._tokens[project_id] = token
            self._save()

    def clear(self, project_id: str) -> None:
        with self._lock:
            if self._tokens.pop(project_id, None) is not None:
                self._save()

    def _save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        _write_private_text(
            self._path,
            json.dumps(self._tokens, indent=2, sort_keys=True) + "\n",
        )
        self._owner_only_acl = _harden_permissions(self._path)
