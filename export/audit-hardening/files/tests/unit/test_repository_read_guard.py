"""F-12: repository reads must never return secrets or follow symlinks.

``LocalRepository`` serves the Implement/Fix agents straight from the project
folder, so whatever it returns travels into the model prompt. The always-denied
list that already guards a change set (``.env*``, ``*.pem``, ``*.key``,
``.git/``, lock files) must therefore guard reads, the repository tree and the
base-file read too.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from asf.tools.local import LocalRepository
from asf.tools.ports import DeniedPathError, RepositoryError

DENIED_PATHS = [
    ".env",
    ".env.local",
    "sub/.env",
    "server.pem",
    "tls/private.key",
]


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "sub").mkdir(parents=True)
    (root / "tls").mkdir()
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (root / "README.md").write_text("readme\n", encoding="utf-8")
    (root / ".env").write_text("ASF_SECRET=hunter2\n", encoding="utf-8")
    (root / ".env.local").write_text("DB_PASSWORD=hunter2\n", encoding="utf-8")
    (root / "sub" / ".env").write_text("TOKEN=hunter2\n", encoding="utf-8")
    (root / "server.pem").write_text("-----BEGIN KEY-----\n", encoding="utf-8")
    (root / "tls" / "private.key").write_text("-----BEGIN KEY-----\n", encoding="utf-8")
    return root


@pytest.mark.parametrize("path", DENIED_PATHS)
def test_denied_file_is_not_readable(tmp_path: Path, path: str) -> None:
    repository = LocalRepository(_project(tmp_path))

    with pytest.raises(DeniedPathError) as excinfo:
        repository.read_file(path, "main")

    assert "must not be read" in str(excinfo.value)
    assert "hunter2" not in str(excinfo.value)


def test_denied_files_are_absent_from_the_tree(tmp_path: Path) -> None:
    repository = LocalRepository(_project(tmp_path))

    tree = repository.list_tree("main")

    assert "src/app.py" in tree
    assert "README.md" in tree
    for path in DENIED_PATHS:
        assert path not in tree
    assert not any(name.startswith(".env") for name in tree)


def test_normal_file_read_is_unchanged(tmp_path: Path) -> None:
    repository = LocalRepository(_project(tmp_path))

    assert repository.read_file("src/app.py", "main") == "print('hello')\n"
    assert repository.read_file("README.md", "main") == "readme\n"


def test_symlink_escaping_the_project_is_refused(tmp_path: Path) -> None:
    root = _project(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside-secret\n", encoding="utf-8")
    os.symlink(outside, root / "escape.txt")
    repository = LocalRepository(root)

    with pytest.raises(RepositoryError) as excinfo:
        repository.read_file("escape.txt", "main")

    assert "outside-secret" not in str(excinfo.value)
    assert "escape.txt" not in repository.list_tree("main")


def test_symlink_inside_the_project_to_denied_file_is_refused(tmp_path: Path) -> None:
    root = _project(tmp_path)
    os.symlink(root / ".env", root / "env-link.txt")
    os.symlink(root / "src" / "app.py", root / "app-link.py")
    repository = LocalRepository(root)

    with pytest.raises(RepositoryError) as excinfo:
        repository.read_file("env-link.txt", "main")
    assert "hunter2" not in str(excinfo.value)

    # A symlink to a perfectly ordinary file is refused too: following a link
    # means reading a path the agent never named.
    with pytest.raises(RepositoryError):
        repository.read_file("app-link.py", "main")

    tree = repository.list_tree("main")
    assert "env-link.txt" not in tree
    assert "app-link.py" not in tree


@pytest.mark.git
def test_base_file_read_denies_a_committed_secret(tmp_path: Path) -> None:
    root = _project(tmp_path)
    for args in (
        ("init", "-b", "main"),
        ("config", "user.name", "Test"),
        ("config", "user.email", "test@local"),
        ("add", "."),
        ("commit", "-m", "init"),
    ):
        subprocess.run(  # noqa: S603
            ["git", "-C", str(root), *args],  # noqa: S607
            check=True,
            capture_output=True,
        )
    repository = LocalRepository(root)

    with pytest.raises(DeniedPathError):
        repository.read_base_file(".env", "HEAD")

    assert repository.read_base_file("src/app.py", "HEAD") == "print('hello')\n"
