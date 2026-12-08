"""Files that hold a credential: written 0600, tightened when they are not.

The model settings file keeps the provider API key, the hosting-token file keeps
per-project access tokens and the data directory keeps the operator token. All
three sit beside ordinary run data, so a default-umask write would leave them
readable by every local account. POSIX gets owner-only mode bits; Windows gets
an owner-only DACL where the API is available.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from pathlib import Path

__all__ = [
    "PRIVATE_FILE_MODE",
    "enforce_private",
    "enforce_private_when_readable",
    "write_private_text",
]

_logger = logging.getLogger(__name__)
# Paths already reported by enforce_private_when_readable: a read-only data
# directory would otherwise log the same warning on every settings reload.
_warned_paths: set[Path] = set()
_warned_lock = threading.Lock()

PRIVATE_FILE_MODE = 0o600

_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_SDDL_REVISION_1 = 1
_OWNER_ONLY_SDDL = "D:P(A;;FA;;;OW)"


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


def enforce_private(path: Path) -> bool:
    """Restrict an existing file to the current user; False when unsupported."""
    if os.name == "posix":
        os.chmod(path, PRIVATE_FILE_MODE)
        return True
    if sys.platform == "win32":
        return _harden_windows_acl(path)
    return False


def enforce_private_when_readable(path: Path) -> bool:
    """Tighten a credential file that is only being *read*; never raises.

    Reading a settings file must not fail because the data directory is
    read-only (a container image, a mounted volume): the file stays as it is,
    the operator gets exactly one warning per path, and the backend starts.
    Writing still goes through :func:`enforce_private`, where a failure means
    a credential may be world-readable and has to surface.
    """
    try:
        return enforce_private(path)
    except OSError as error:
        with _warned_lock:
            first = path not in _warned_paths
            _warned_paths.add(path)
        if first:
            _logger.warning(
                "Could not restrict %s to owner-only permissions (%s); the file is read as-is",
                path.name,
                error.strerror or type(error).__name__,
            )
        return False


def write_private_text(path: Path, content: str) -> None:
    """Replace ``path`` with ``content``, private from the first byte.

    The file is created with owner-only mode in the ``os.open`` call itself, so
    there is no window where a credential sits in a world-readable file; an
    existing file keeps its old mode through the truncate, which the trailing
    ``enforce_private`` then corrects.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        descriptor = os.open(path, flags, PRIVATE_FILE_MODE)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
    else:
        path.write_text(content, encoding="utf-8")
    enforce_private(path)
