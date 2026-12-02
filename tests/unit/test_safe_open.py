from __future__ import annotations

import errno
import io
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

from asf.tools import _safe_open


def _create_dir_link(link_path: Path, target_dir: Path) -> None:
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
    except OSError:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            check=True,
            capture_output=True,
        )


def test_read_contained_nofollow_rejects_traversal_and_invalid_paths(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("TOP_SECRET\n", encoding="utf-8")
    root = tmp_path / "repo"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "ok.txt").write_bytes(b"hello")

    bad_paths = [
        "",
        ".",
        "..",
        "/",
        "//",
        "sub//ok.txt",
        "./sub/ok.txt",
        "sub/./ok.txt",
        "sub/.",
        "sub/ok.txt/",
        "../outside.txt",
        "sub/../../outside.txt",
        "/etc/passwd",
        "C:/Windows/win.ini",
        "sub\\ok.txt",
        "sub/ok\0.txt",
    ]
    for bad in bad_paths:
        assert _safe_open.read_contained_nofollow_bytes(root, bad, 1024) is None

    assert _safe_open.read_contained_nofollow_bytes(root, "sub/ok.txt", 1024) == b"hello"


def test_win32_nofollow_rejects_junction_race_and_missing_api(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP_SECRET\n", encoding="utf-8")
    root = tmp_path / "repo"
    sub = root / "sub"
    sub.mkdir(parents=True)
    (sub / "secret.txt").write_text("inside\n", encoding="utf-8")

    orig_verify = _safe_open._win_verified_root
    swapped = False

    def _racy_verify(k32: Any, target_root: Path) -> str | None:
        nonlocal swapped
        res = orig_verify(k32, target_root)
        if not swapped:
            swapped = True
            (sub / "secret.txt").unlink()
            sub.rmdir()
            _create_dir_link(sub, outside)
        return res

    if os.name == "nt":
        monkeypatch.setattr(_safe_open, "_win_verified_root", _racy_verify)
        assert _safe_open.read_contained_nofollow_bytes(root, "sub/secret.txt", 1024) is None
    else:
        monkeypatch.setattr(_safe_open.os, "name", "nt")

    monkeypatch.setattr(_safe_open, "_win_kernel32", lambda: None)
    assert _safe_open._read_win32_nofollow(root, "sub/secret.txt", 1024) is None


def test_posix_nofollow_dir_fd_chain_race_and_no_fallback(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    root = tmp_path / "repo"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "ok.txt").write_bytes(b"ok")

    if os.name == "posix":
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_bytes(b"TOP_SECRET")
        os.symlink(outside, root / "link_dir")
        assert _safe_open.read_contained_nofollow_bytes(root, "link_dir/secret.txt", 1024) is None
        assert _safe_open.read_contained_nofollow_bytes(root, "sub/ok.txt", 1024) == b"ok"
        return

    # On non-POSIX hosts (Windows), verify _read_posix_nofollow fail-closed and dir_fd chain
    monkeypatch.delattr(_safe_open.os, "O_NOFOLLOW", raising=False)
    assert _safe_open._read_posix_nofollow(root, "sub/ok.txt", 1024) is None

    o_nofollow = 0x20000
    o_directory = 0x10000
    monkeypatch.setattr(_safe_open.os, "O_NOFOLLOW", o_nofollow, raising=False)
    monkeypatch.setattr(_safe_open.os, "O_DIRECTORY", o_directory, raising=False)

    opened: list[tuple[Any, int, int | None]] = []
    closed: list[int] = []
    next_fd = iter(range(100, 120))

    def _fake_open(path: Any, flags: int, dir_fd: int | None = None) -> int:
        opened.append((path, flags, dir_fd))
        if path == "ok.txt":
            raise OSError(errno.ELOOP, "Too many levels of symbolic links")
        return next(next_fd)

    monkeypatch.setattr(_safe_open.os, "open", _fake_open)
    monkeypatch.setattr(_safe_open.os, "supports_dir_fd", {_safe_open.os.open})
    monkeypatch.setattr(_safe_open.os, "close", lambda fd: closed.append(fd))
    assert _safe_open._read_posix_nofollow(root, "sub/ok.txt", 1024) is None
    assert [entry[1] & o_nofollow for entry in opened] == [o_nofollow, o_nofollow, o_nofollow]
    assert opened[1][2] == 100 and opened[2][2] == 101
    assert set(closed) == {100, 101}

    # Successful POSIX read path via dir_fd + fstat
    opened.clear()
    closed.clear()

    def _fake_open_ok(path: Any, flags: int, dir_fd: int | None = None) -> int:
        opened.append((path, flags, dir_fd))
        return next(next_fd)

    class _FakeStat:
        st_mode = stat.S_IFREG | 0o644
        st_size = 2

    class _FakeStream(io.BytesIO):
        def fileno(self) -> int:
            return 999

    monkeypatch.setattr(_safe_open.os, "open", _fake_open_ok)
    monkeypatch.setattr(_safe_open.os, "supports_dir_fd", {_safe_open.os.open})
    monkeypatch.setattr(_safe_open.os, "fdopen", lambda fd, mode: _FakeStream(b"ok"))
    monkeypatch.setattr(_safe_open.os, "fstat", lambda fd: _FakeStat())
    assert _safe_open._read_posix_nofollow(root, "sub/ok.txt", 1024) == b"ok"
