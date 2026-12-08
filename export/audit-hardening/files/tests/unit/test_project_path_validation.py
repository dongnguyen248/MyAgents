"""A2: a project's ``repository.path`` is validated on create and update.

A path that cannot serve as a working tree (missing, a file, relative, the
filesystem root, the user's home) is refused with a ``ValueError`` that the
API already maps to HTTP 422. Projects without a path are untouched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from asf.api.service import profile_checks
from tests.unit.test_api_service import NEW_PROJECT, build_service


def _payload(path: object) -> dict:
    return {
        **NEW_PROJECT,
        "repository": {"provider": "github", "path": path},
    }


def test_create_project_with_a_real_folder_is_accepted(tmp_path: Path) -> None:
    service, _metrics = build_service()

    created = service.create_project(_payload(str(tmp_path)))

    assert created["repositoryPath"] == str(tmp_path)


def test_create_project_without_a_path_is_unchanged() -> None:
    service, _metrics = build_service()

    created = service.create_project(dict(NEW_PROJECT))

    assert created["repositoryPath"] == ""


@pytest.mark.parametrize("path", ["", "   "])
def test_blank_path_means_no_local_folder(path: str) -> None:
    service, _metrics = build_service()

    created = service.create_project(_payload(path))

    assert created["repositoryPath"] == ""


def test_missing_folder_is_refused(tmp_path: Path) -> None:
    service, _metrics = build_service()

    with pytest.raises(ValueError, match="does not exist"):
        service.create_project(_payload(str(tmp_path / "missing")))


def test_file_is_not_a_folder(tmp_path: Path) -> None:
    service, _metrics = build_service()
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")

    with pytest.raises(ValueError, match="not a directory"):
        service.create_project(_payload(str(file_path)))


def test_relative_path_is_refused() -> None:
    service, _metrics = build_service()

    with pytest.raises(ValueError, match="absolute"):
        service.create_project(_payload("projects/some-repo"))


def test_filesystem_root_is_refused() -> None:
    service, _metrics = build_service()

    with pytest.raises(ValueError, match="filesystem root"):
        service.create_project(_payload("/"))


def test_home_directory_is_refused() -> None:
    service, _metrics = build_service()

    with pytest.raises(ValueError, match="home directory"):
        service.create_project(_payload(str(Path.home())))


def test_unreadable_folder_is_refused(tmp_path: Path, monkeypatch) -> None:
    service, _metrics = build_service()
    monkeypatch.setattr(profile_checks.os, "access", lambda *args, **kwargs: False)

    with pytest.raises(ValueError, match="not readable"):
        service.create_project(_payload(str(tmp_path)))


def test_update_refuses_a_bad_path_and_keeps_the_stored_one(tmp_path: Path) -> None:
    service, _metrics = build_service()

    with pytest.raises(ValueError, match="does not exist"):
        service.update_project("proj-1", {"repository": {"path": str(tmp_path / "gone")}})

    stored = next(p for p in service.list_projects() if p["id"] == "proj-1")
    assert stored["repositoryPath"] == ""


def test_update_accepts_a_real_folder(tmp_path: Path) -> None:
    service, _metrics = build_service()

    updated = service.update_project("proj-1", {"repository": {"path": str(tmp_path)}})

    assert updated["repositoryPath"] == str(tmp_path)


def test_api_maps_a_bad_path_to_422(tmp_path: Path) -> None:
    pytest.importorskip("fastapi", reason="requires the api extra")
    from fastapi.testclient import TestClient

    from asf.api.app import create_app

    service, _metrics = build_service()
    client = TestClient(create_app(service))

    response = client.post("/projects", json=_payload(str(tmp_path / "missing")))

    assert response.status_code == 422
    assert "does not exist" in response.text
