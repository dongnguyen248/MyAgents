"""Platform-specific no-follow bounded file reading inside a root directory."""

from __future__ import annotations

import ctypes
import importlib
import os
import stat
from ctypes import wintypes
from pathlib import Path, PurePosixPath
from typing import Any

from asf.agents._shared.paths import check_denied_paths
from asf.tools.changeset_apply import resolve_within
from asf.tools.ports import (
    FileNotFoundInRepository,
    FileTooLargeError,
    RepositoryError,
    safe_path_label,
)

_GENERIC_READ = 0x80000000
_FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
_OPEN_EXISTING = 3
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
_FILE_BASIC_INFO_CLASS = 0
_PATH_BUF_CHARS = 32768
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _FileBasicInfo(ctypes.Structure):
    _fields_ = [
        ("CreationTime", ctypes.c_longlong),
        ("LastAccessTime", ctypes.c_longlong),
        ("LastWriteTime", ctypes.c_longlong),
        ("ChangeTime", ctypes.c_longlong),
        ("FileAttributes", wintypes.DWORD),
    ]


def _win_configure_handle_api(k32: Any) -> None:
    k32.GetFileInformationByHandleEx.restype = wintypes.BOOL
    k32.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    k32.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]


def _win_kernel32() -> Any | None:
    windll = getattr(ctypes, "WinDLL", None)
    if windll is None:
        return None
    k32 = windll("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _win_configure_handle_api(k32)
    return k32


def _win_open_handle(k32: Any, path: Path, *, is_dir: bool) -> Any | None:
    flags = _FILE_FLAG_OPEN_REPARSE_POINT | (_FILE_FLAG_BACKUP_SEMANTICS if is_dir else 0)
    handle = k32.CreateFileW(
        str(path),
        _GENERIC_READ,
        _FILE_SHARE_ALL,
        None,
        _OPEN_EXISTING,
        flags,
        None,
    )
    if not handle or handle == _INVALID_HANDLE_VALUE:
        return None
    return handle


def _win_handle_info(k32: Any, handle: Any) -> tuple[int, str] | None:
    info = _FileBasicInfo()
    if not k32.GetFileInformationByHandleEx(
        handle,
        _FILE_BASIC_INFO_CLASS,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ):
        return None
    buf = ctypes.create_unicode_buffer(_PATH_BUF_CHARS)
    length = k32.GetFinalPathNameByHandleW(handle, buf, _PATH_BUF_CHARS, 0)
    if length == 0 or length >= _PATH_BUF_CHARS:
        return None
    return int(info.FileAttributes), buf.value[:length]


def _win_is_within(final_path: str, root_final: str) -> bool:
    norm_final = os.path.normcase(final_path)
    norm_root = os.path.normcase(root_final.rstrip("\\"))
    return norm_final == norm_root or norm_final.startswith(norm_root + "\\")


def _win_verify_ancestors(
    k32: Any,
    root: Path,
    root_final: str,
    parts: tuple[str, ...],
) -> bool:
    cur = root
    for part in parts[:-1]:
        cur = cur / part
        handle = _win_open_handle(k32, cur, is_dir=True)
        if handle is None:
            return False
        try:
            res = _win_handle_info(k32, handle)
            if res is None:
                return False
            attrs, final_dir = res
            if attrs & _FILE_ATTRIBUTE_REPARSE_POINT or not (attrs & _FILE_ATTRIBUTE_DIRECTORY):
                return False
            if not _win_is_within(final_dir, root_final):
                return False
        finally:
            k32.CloseHandle(handle)
    return True


def _win_read_handle(k32: Any, handle: Any, max_bytes: int) -> bytes | None:
    msvcrt = importlib.import_module("msvcrt")
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except OSError:
        k32.CloseHandle(handle)
        return None
    try:
        with os.fdopen(fd, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
                return None
            data = stream.read(max_bytes + 1)
            return None if len(data) > max_bytes else data
    except OSError:
        return None


def _win_verified_root(k32: Any, root: Path) -> str | None:
    root_handle = _win_open_handle(k32, root, is_dir=True)
    if root_handle is None:
        return None
    try:
        root_info = _win_handle_info(k32, root_handle)
        if root_info is None or (root_info[0] & _FILE_ATTRIBUTE_REPARSE_POINT):
            return None
        return root_info[1]
    finally:
        k32.CloseHandle(root_handle)


def _win_verify_file_handle(k32: Any, file_handle: Any, root_final: str) -> bool:
    file_info = _win_handle_info(k32, file_handle)
    if file_info is None:
        return False
    attrs, file_final = file_info
    if attrs & (_FILE_ATTRIBUTE_REPARSE_POINT | _FILE_ATTRIBUTE_DIRECTORY):
        return False
    return _win_is_within(file_final, root_final)


def _read_win32_nofollow(root: Path, rel_path: str, max_bytes: int) -> bytes | None:
    k32 = _win_kernel32()
    parts = PurePosixPath(rel_path).parts
    if k32 is None or not parts:
        return None
    root_final = _win_verified_root(k32, root)
    if root_final is None or not _win_verify_ancestors(k32, root, root_final, parts):
        return None
    file_handle = _win_open_handle(k32, root / Path(*parts), is_dir=False)
    if file_handle is None:
        return None
    if not _win_verify_file_handle(k32, file_handle, root_final):
        k32.CloseHandle(file_handle)
        return None
    return _win_read_handle(k32, file_handle, max_bytes)


def _posix_open_nofollow(
    root: Path, parts: tuple[str, ...], o_nofollow: int, o_dir: int
) -> int | None:
    try:
        cur_fd = os.open(root, os.O_RDONLY | o_dir | o_nofollow)
    except OSError:
        return None
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | o_dir | o_nofollow, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        return os.open(parts[-1], os.O_RDONLY | o_nofollow, dir_fd=cur_fd)
    except OSError:
        return None
    finally:
        os.close(cur_fd)


def _read_posix_nofollow(root: Path, rel_path: str, max_bytes: int) -> bytes | None:
    o_nofollow = getattr(os, "O_NOFOLLOW", None)
    o_directory = getattr(os, "O_DIRECTORY", None)
    parts = PurePosixPath(rel_path).parts
    if o_nofollow is None or o_directory is None or os.open not in os.supports_dir_fd or not parts:
        return None
    file_fd = _posix_open_nofollow(root, parts, o_nofollow, o_directory)
    if file_fd is None:
        return None
    try:
        with os.fdopen(file_fd, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
                return None
            data = stream.read(max_bytes + 1)
            return None if len(data) > max_bytes else data
    except OSError:
        return None


def _validated_parts(root: Path, rel_path: str) -> tuple[str, ...] | None:
    if (
        not rel_path
        or "\0" in rel_path
        or "\\" in rel_path
        or rel_path.startswith("/")
        or rel_path.endswith("/")
    ):
        return None
    raw_parts = rel_path.split("/")
    if any(part in ("", ".", "..") for part in raw_parts):
        return None
    parts = PurePosixPath(rel_path).parts
    if tuple(raw_parts) != parts:
        return None
    try:
        resolve_within(root, rel_path)
    except RepositoryError:
        return None
    return parts


def read_contained_nofollow_bytes(root: Path, rel_path: str, max_bytes: int) -> bytes | None:
    """Safely open and read up to max_bytes without following any symlink/junction."""
    if max_bytes < 0:
        return None
    parts = _validated_parts(root, rel_path)
    if parts is None:
        return None
    clean_rel = "/".join(parts)
    if os.name == "nt":
        return _read_win32_nofollow(root, clean_rel, max_bytes)
    if os.name == "posix":
        return _read_posix_nofollow(root, clean_rel, max_bytes)
    return None


def is_denied_repo_path(path: str) -> bool:
    """True when path matches any ALWAYS_DENIED_* rule."""
    return bool(check_denied_paths(path.replace("\\", "/")))


def assert_allowed_repo_path(root: Path, path: str, ref: str) -> Path:
    """Ensure path and its resolved target are inside root and not denied."""
    if is_denied_repo_path(path):
        raise RepositoryError(
            f"Access denied for protected path: {safe_path_label(path)!r}", path=path, ref=ref
        )
    target = resolve_within(root, path)
    resolved_rel = target.relative_to(root.resolve()).as_posix()
    if is_denied_repo_path(resolved_rel):
        raise RepositoryError(
            f"Access denied for protected path: {safe_path_label(path)!r}", path=path, ref=ref
        )
    return target


def read_repo_text_nofollow(root: Path, path: str, ref: str, max_bytes: int) -> str:
    """Read UTF-8 text from root without following symlinks or exposing denied paths."""
    target = assert_allowed_repo_path(root, path, ref)
    if not target.is_file():
        raise FileNotFoundInRepository(path, ref)
    if target.stat().st_size > max_bytes:
        raise FileTooLargeError(path, ref, max_bytes=max_bytes)
    raw = read_contained_nofollow_bytes(root, path.replace("\\", "/"), max_bytes)
    if raw is None:
        raise RepositoryError(
            f"Cannot safely read path: {safe_path_label(path)!r}", path=path, ref=ref
        )
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise RepositoryError(
            f"Invalid UTF-8: {safe_path_label(path)}", path=path, ref=ref
        ) from None
