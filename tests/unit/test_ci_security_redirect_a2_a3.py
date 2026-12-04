"""Tests for A2 (retrigger scopes/idempotency) and A3 (redirect/streaming log safety)."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from asf.integrations.hosting.ci_logs import (
    collect_failed_job_evidence,
    retrigger_provider_pipeline,
)
from asf.integrations.hosting.github import GitHubProvider
from asf.integrations.hosting.http import JsonHttpClient, UrllibTransport
from asf.integrations.hosting.ports import FailedJob, HostingError
from asf.orchestrator.ci_escalation import CI_ESCALATED_STAGE
from asf.orchestrator.ci_feedback import handle_ci_gate_failure
from asf.orchestrator.ci_push_state import IntegrationContext
from tests.unit.test_ci_feedback_c3 import (
    _code_loop_definition,
    _FakeCiProvider,
    _make_orch,
    _make_run_at_testing,
)


def test_retrigger_disabled_by_default_and_handles_403_write_scope() -> None:
    orch = _make_orch(_code_loop_definition())
    run = _make_run_at_testing(orch)
    provider = _FakeCiProvider(
        [
            FailedJob(
                id="j1", name="unit", url="https://ci/1", failure_reason="runner system failure"
            )
        ],
        {"j1": "runner system failure"},
    )
    ctx = IntegrationContext(repo_path=Path("."), worktree_path=Path("."), provider=provider)
    gate = SimpleNamespace(commit_sha="a" * 40, code="CI_FAILED", message="CI failed", checks=())

    # Default allowRetrigger=False -> escalates cleanly without calling retrigger
    with orch._edit(run.id) as edited:
        handle_ci_gate_failure(orch, edited, ctx, gate)
    assert orch.get(run.id).state.stage == CI_ESCALATED_STAGE
    assert provider.retriggered == []

    # Token without write scope (403) -> escalates with CI_RETRIGGER_FORBIDDEN
    class _ForbiddenProvider(_FakeCiProvider):
        def retrigger_pipeline(self, *, branch: str = "", commit_sha: str = "") -> bool:
            raise HostingError("Forbidden", status=403, retryable=False)

    run2 = _make_run_at_testing(orch)
    with orch._edit(run2.id) as edited:
        edited.context["project"] = {"ci": {"allowRetrigger": True}}
        handle_ci_gate_failure(
            orch,
            edited,
            IntegrationContext(
                repo_path=Path("."),
                worktree_path=Path("."),
                provider=_ForbiddenProvider(provider._jobs, provider._logs),
            ),
            gate,
        )
    esc = orch.get(run2.id)
    assert esc.state.stage == CI_ESCALATED_STAGE
    ev = [
        o.event for o in esc.observations if o.event and o.event.event_type == "WORKFLOW_ESCALATED"
    ][-1]
    assert ev.metadata["reason"] == "CI_RETRIGGER_FORBIDDEN"


def test_retrigger_is_idempotent_when_pipeline_already_running() -> None:
    calls: list[tuple[str, str]] = []

    def _transport(method: str, url: str, _headers: Any, _body: Any) -> Any:
        from asf.integrations.hosting.http import HttpResponse

        calls.append((method, url))
        if method == "GET":
            return HttpResponse(
                200,
                b'{"workflow_runs": [{"id": 99, "status": "in_progress", "html_url": "https://github.com/o/r/actions/runs/99"}]}',
            )
        raise AssertionError("POST must not be called when workflow run is already in_progress")

    provider = GitHubProvider(
        api_base="https://api.github.com",
        owner="o",
        repo="r",
        token="tok",
        transport=_transport,
    )
    ref = retrigger_provider_pipeline(provider, branch="main", commit_sha="a" * 40)
    assert ref is not None
    assert ref.id == "99"
    assert calls == [
        (
            "GET",
            "https://api.github.com/repos/o/r/actions/runs?head_sha=" + "a" * 40 + "&per_page=5",
        )
    ]


def test_redirect_strips_authorization_on_different_host_and_bounds_50mb_stream() -> None:
    seen_auth: list[tuple[str, str | None]] = []

    class _TargetHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen_auth.append(("target", self.headers.get("Authorization")))
            if self.path == "/big":
                self.send_response(200)
                self.end_headers()
                chunk = b"PADDING_LINE_0123456789\n" * 4096
                for _ in range(520):  # ~50 MB streamed
                    self.wfile.write(chunk)
                self.wfile.write(b"FAILED tests/unit/test_x.py::test_last_line\n")
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"redirected log ok\n")

        def log_message(self, *_args: Any) -> None:
            return

    target_srv = ThreadingHTTPServer(("localhost", 0), _TargetHandler)
    target_port = target_srv.server_address[1]

    class _OriginHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen_auth.append(("origin", self.headers.get("Authorization")))
            if self.path == "/loop":
                self.send_response(302)
                self.send_header("Location", "/loop")
                self.end_headers()
                return
            if self.path == "/expired":
                self.send_response(410)
                self.end_headers()
                return
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{target_port}{self.path}")
            self.end_headers()

        def log_message(self, *_args: Any) -> None:
            return

    origin_srv = ThreadingHTTPServer(("127.0.0.1", 0), _OriginHandler)
    origin_port = origin_srv.server_address[1]
    t1 = threading.Thread(target=target_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=origin_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()
    try:
        client = JsonHttpClient(
            f"http://127.0.0.1:{origin_port}",
            {"Authorization": "Bearer super_secret_token_xyz"},
            UrllibTransport(timeout_seconds=10.0),
        )
        body = client.request_text("GET", "/ok", max_bytes=4096)
        assert "redirected log ok" in body
        assert ("origin", "Bearer super_secret_token_xyz") in seen_auth
        assert ("target", None) in seen_auth

        # Redirect loop -> HostingError
        with pytest.raises(HostingError, match="Redirect loop"):
            client.request_text("GET", "/loop", max_bytes=4096)

        # 50 MB stream -> tail captured within max_bytes without buffering 50 MB
        big_tail = client.request_text("GET", "/big", max_bytes=8192)
        assert len(big_tail.encode("utf-8")) <= 8192
        assert "test_last_line" in big_tail

        # 410 expired log -> collect_failed_job_evidence marks logsUnavailable=True
        class _ExpiredProvider:
            def failed_jobs(self, *, branch: str = "", commit_sha: str = "") -> list[FailedJob]:
                return [FailedJob(id="1", name="unit", url="https://ci/1")]

            def job_log_tail(self, *, job_id: str, max_bytes: int = 65_536) -> str:
                return client.request_text("GET", "/expired", max_bytes=max_bytes)

        jobs, unavail = collect_failed_job_evidence(
            _ExpiredProvider(), branch="m", commit_sha="a" * 40
        )
        assert len(jobs) == 1
        assert unavail is True
    finally:
        origin_srv.shutdown()
        target_srv.shutdown()
        origin_srv.server_close()
        target_srv.server_close()
