"""End-to-end dashboard API chain: run -> approve SPEC -> approve PLAN."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from fastapi.testclient import TestClient

from asf.api.app import create_app
from tests.unit.test_api_service import build_service


def test_dashboard_api_full_chain():
    service, _metrics = build_service()
    client = TestClient(create_app(service))

    created = client.post(
        "/runs",
        json={
            "taskId": "task-1",
            "projectId": "proj-1",
            "inputs": {"spec": {"requirement": "Build a calculator"}},
        },
    )
    assert created.status_code == 201
    run_id = created.json()["id"]
    # Auto-advance: creation already ran the spec step to its gate (the
    # drive runs in the background; wait for it to park the run).
    service.wait_for_drives()
    assert client.get(f"/workflows/{run_id}").json()["status"] == "WAITING_APPROVAL"

    def tick() -> dict:
        response = client.post(f"/runs/{run_id}/tick")
        assert response.status_code == 200
        return response.json()

    def pending_approval() -> dict:
        approvals = client.get("/approvals").json()
        assert len(approvals) == 1
        return approvals[0]

    workflow = tick()
    assert workflow["status"] == "WAITING_APPROVAL"
    spec_approval = pending_approval()
    assert spec_approval["type"] == "SPEC"
    assert client.get("/tasks/task-1").json()["status"] == "SPEC_REVIEW"

    decided = client.post(
        f"/approvals/{spec_approval['id']}/decision",
        json={"decision": "APPROVE"},
    )
    assert decided.json()["status"] == "APPROVED"

    workflow = tick()
    assert workflow["status"] == "WAITING_APPROVAL"
    plan_approval = pending_approval()
    assert plan_approval["type"] == "PLAN"
    assert client.get("/tasks/task-1").json()["status"] == "PLAN_REVIEW"
    states = {step["id"]: step["state"] for step in workflow["steps"]}
    assert states["spec_approval"] == "done"
    assert states["plan_approval"] == "active"

    decided = client.post(
        f"/approvals/{plan_approval['id']}/decision",
        json={"decision": "APPROVE"},
    )
    assert decided.json()["status"] == "APPROVED"

    service.wait_for_drives()
    workflow = client.get(f"/workflows/{run_id}").json()
    assert workflow["status"] == "COMPLETED"
    assert all(step["state"] == "done" for step in workflow["steps"])
    task = client.get("/tasks/task-1").json()
    assert task["status"] == "COMPLETED"
    assert task["durationSec"] is not None
    assert client.get("/approvals").json() == []
    assert client.get("/activity").json()
    assert client.get(
        "/activity",
        params={"taskId": "task-1"},
    ).json()


def test_project_branches_and_target_branch_validation(tmp_path):
    import subprocess
    from pathlib import Path

    repo = Path(tmp_path) / "repo"
    repo.mkdir()
    for args in (
        ("init", "-b", "master"),
        ("config", "user.name", "Test"),
        ("config", "user.email", "test@local"),
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)  # noqa: S603, S607
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    for args in (("add", "."), ("commit", "-m", "init"), ("branch", "feature-x")):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)  # noqa: S603, S607

    service, _metrics = build_service()
    service.create_project(
        {
            "id": "git-proj",
            "name": "Git Proj",
            "repository": {"provider": "github", "path": str(repo)},
            "technology": {"backend": ["python"], "frontend": []},
            "workflow": "software-development",
        }
    )
    client = TestClient(create_app(service))

    resp = client.get("/projects/git-proj/branches")
    assert resp.status_code == 200
    assert resp.json() == {
        "projectId": "git-proj",
        "isGitRepo": True,
        "branches": ["feature-x", "master"],
        "currentBranch": "master",
    }
    assert client.get("/projects/missing-proj/branches").status_code == 404

    bad = client.post(
        "/runs",
        json={
            "taskId": "t-bad",
            "projectId": "git-proj",
            "inputs": {"spec": {"requirement": "Test"}},
            "context": {"targetBranch": "main"},
        },
    )
    assert bad.status_code == 422

    ok = client.post(
        "/runs",
        json={
            "taskId": "t-ok",
            "projectId": "git-proj",
            "inputs": {"spec": {"requirement": "Test"}},
            "context": {"targetBranch": "feature-x"},
        },
    )
    assert ok.status_code == 201
    service.wait_for_drives()
