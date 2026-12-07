"""Terminal Teams report builder and webhook notifier (What / Why / How / Risk)."""

from __future__ import annotations

import http.client
import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from asf.agents._shared.security import redact_text
from asf.orchestrator.execution import WorkflowExecution

_INTERNAL_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\[^\s\"'<>|]+|/(?:Users|home|tmp|var|etc|opt|srv|root)/[^\s\"'<>|]+)"
)
_MAX_TEXT = 400


def sanitize_teams_text(text: str) -> str:
    """Redact secrets and strip local/internal filesystem paths from Teams text."""
    redacted = redact_text(text)
    cleaned = _INTERNAL_PATH_RE.sub("[PATH]", redacted)
    return cleaned[:_MAX_TEXT]


def _format_steps(steps: dict[str, str]) -> str:
    if not steps:
        return "none"
    return ", ".join(f"{k}={v}" for k, v in steps.items())


def _risk_line(run: WorkflowExecution) -> str:
    last_err = run.errors[-1] if run.errors else None
    if last_err is not None and run.integration_steps.get("directCommit") == "PASSED":
        sha = (run.pushed_commit_sha or "unknown")[:12]
        branch = run.target_branch or "targetBranch"
        return (
            f"Local commit {sha} retained on {branch}; push failed. "
            "Manager action: run 'git pull --rebase && git push' or 'git reset HEAD~1'."
        )
    if last_err is not None and run.integration_steps.get("mergeTarget") == "PASSED":
        return "Local target branch has an unpushed merge commit; no automatic rollback performed."
    if last_err is not None:
        return f"Run ended with {last_err.code}; target branch was not modified."
    if run.integration_steps.get("directPush") == "PASSED":
        return "Committed and pushed directly to target branch; no rollback required."
    return "Merged and pushed cleanly; no rollback required."


def build_teams_report_sections(run: WorkflowExecution) -> dict[str, str]:
    """Build sanitized What / Why / How / Risk sections for a terminal run."""
    status = run.state.stage
    last_err = run.errors[-1] if run.errors else None
    what = (
        f"Status: {status} | Task: {run.task_id} | "
        f"Branch: {run.branch_name or '-'} -> {run.target_branch or '-'} | "
        f"CI commit: {(run.ci_verified_commit_sha or '-')[:12]} | "
        f"Pushed commit: {(run.pushed_commit_sha or '-')[:12]}"
    )
    why = (
        last_err.message
        if last_err is not None
        else "Local tests, CI gate, target merge, and origin push completed."
    )
    how = f"Steps: {_format_steps(run.integration_steps)}"
    risk = _risk_line(run)
    return {
        "What": sanitize_teams_text(what),
        "Why": sanitize_teams_text(why),
        "How": sanitize_teams_text(how),
        "Risk": sanitize_teams_text(risk),
    }


def build_teams_report_payload(run: WorkflowExecution) -> dict[str, Any]:
    """Return an Adaptive Card payload for a terminal workflow run."""
    sections = build_teams_report_sections(run)
    facts = [{"title": key, "value": val} for key, val in sections.items()]
    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {
                    "type": "AdaptiveCard",
                    "version": "1.3",
                    "body": [
                        {
                            "type": "TextBlock",
                            "text": sanitize_teams_text(
                                f"ASF Run {run.state.stage}: {run.project_id} / {run.task_id}"
                            ),
                            "weight": "Bolder",
                            "wrap": True,
                        },
                        {"type": "FactSet", "facts": facts},
                    ],
                },
            }
        ],
    }


def _post_json(webhook_url: str, payload: dict[str, Any]) -> None:
    parts = urlsplit(webhook_url)
    if parts.scheme != "https" or not parts.netloc:
        raise ValueError("Teams webhook URL must use https")
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    conn = http.client.HTTPSConnection(parts.netloc, timeout=10)
    try:
        conn.request(
            "POST",
            path,
            body=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        if resp.status >= 400:
            raise RuntimeError(f"Teams webhook returned HTTP {resp.status}")
    finally:
        conn.close()


def send_teams_report(
    run: WorkflowExecution,
    *,
    webhook_url: str | None,
    transport: Callable[[str, dict[str, Any]], None] | None = None,
) -> bool:
    """Send terminal Teams report; returns True on success, False on any failure."""
    if not webhook_url or not webhook_url.startswith("https://"):
        return False
    payload = build_teams_report_payload(run)
    sender = transport if transport is not None else _post_json
    try:
        sender(webhook_url, payload)
    except Exception:
        return False
    return True
