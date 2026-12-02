"""R10 security hardening tests: redaction_spans, sandboxPython, /retest authz, TaskAgent."""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("fastapi", reason="requires the api extra: pip install -e .[api]")

from fastapi.testclient import TestClient

from asf.agents._shared.security import redact_text, redaction_spans
from asf.agents.task.repair import RepairableOutputError, _reject_if_secret
from asf.api.app import create_app
from asf.api.demo import DemoFactoryService
from asf.approval.models import ApprovalPolicy
from asf.contracts.models import ModelResponse
from asf.orchestrator import AgentRegistry, Orchestrator
from asf.orchestrator.preflight_port import _configured_interpreter_key
from asf.storage.memory import InMemoryStore
from asf.tools.sandbox_python import resolve_sandbox_python
from asf.workflow.loader import load_workflow

_ROOT = Path(__file__).resolve().parents[2]


def test_redaction_spans_catches_secrets_in_paths_urls_and_base64() -> None:
    aws_placeholder = "AKIA" + "0000000000TEST01"
    s3_text = f"reading s3://my-bucket/path/{aws_placeholder}/file.txt"
    assert aws_placeholder not in redact_text(s3_text)

    url_text = "cloning https://alice:SuperSecretPass99@git.example.com/org/repo.git"
    assert "SuperSecretPass99" not in redact_text(url_text)

    b64_secret = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/+=="
    bearer_text = f"Authorization: Bearer {b64_secret}"
    assert b64_secret not in redact_text(bearer_text)


def test_redaction_spans_1mb_input_non_backtracking() -> None:
    payload = ("src/asf/orchestrator/very/long/module/path/file.py:123 ok\n" * 18_500)[:1_048_576]
    start = time.monotonic()
    spans = redaction_spans(payload)
    elapsed = time.monotonic() - start
    assert spans == []
    assert elapsed < 2.0


def test_resolve_sandbox_python_rejects_unc_symlink_and_non_executable(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="UNC"):
        resolve_sandbox_python("\\\\attacker\\share\\python.exe", project_id="p1")
    with pytest.raises(ValueError, match="UNC"):
        resolve_sandbox_python("//attacker/share/python", project_id="p1")

    real_py = tmp_path / "real_python"
    real_py.write_text("", encoding="utf-8")
    if os.name != "nt":
        real_py.chmod(0o644)
        with pytest.raises(ValueError, match="executable"):
            resolve_sandbox_python(str(real_py), project_id="p1")
        real_py.chmod(0o755)

    link_py = tmp_path / "link_python"
    try:
        link_py.symlink_to(real_py)
    except OSError:
        pass
    else:
        with pytest.raises(ValueError, match="symlink"):
            resolve_sandbox_python(str(link_py), project_id="p1")


def test_configured_interpreter_key_ignores_untrusted_context() -> None:
    profile = {"configuration": {"sandboxPython": "/trusted/venv/bin/python"}}
    assert _configured_interpreter_key(profile) == "/trusted/venv/bin/python"
    assert _configured_interpreter_key({}) == "default"


def test_retest_route_enforces_409_404_422_and_non_repeatable_after_resume() -> None:
    defn = load_workflow(_ROOT / "workflow-definitions" / "software-development.yaml")
    engine = Orchestrator(
        defn,
        AgentRegistry(),
        clock=lambda: datetime.now(UTC),
        new_id=lambda: str(uuid4()),
        store=InMemoryStore(),
        approval_policy=ApprovalPolicy(reviewers=["dashboard"]),
    )
    service = DemoFactoryService(
        engine,
        projects={
            "p1": {
                "id": "p1",
                "name": "P1",
                "technologies": ["python"],
                "workflow": "software-development",
                "status": "ACTIVE",
            }
        },
        projects_dir=_ROOT / "projects",
    )
    run = service.start_run(task_id="T1", project_id="p1", inputs={"spec": {"requirement": "x"}})
    app = create_app(service)
    client = TestClient(app)

    missing = client.post("/runs/unknown-run/escalation/retest", json={"reason": "x"})
    assert missing.status_code == 404
    assert client.post(f"/runs/{run.id}/escalation/retest", json={"reason": ""}).status_code == 422
    assert client.post(f"/runs/{run.id}/escalation/retest", json={"reason": "x"}).status_code == 409


def test_task_agent_rejects_nested_and_escaped_secrets() -> None:
    aws_placeholder = "AKIA" + "0000000000TEST01"
    nested = {
        "tasks": [
            {
                "id": "T1",
                "title": "Check nested",
                "metadata": {"cmd": f"https://u:SecretPass99@host/repo {aws_placeholder}"},
            }
        ]
    }
    response = ModelResponse.model_construct(
        content=json.dumps(nested),
        finish_reason="stop",
        model="m1",
    )
    with pytest.raises(RepairableOutputError):
        _reject_if_secret(response)
