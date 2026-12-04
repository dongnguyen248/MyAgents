"""Tests for A1: URL-preserving redaction & sanitize_url across CI and shared security."""

from __future__ import annotations

import pytest

from asf.agents._shared.security import redact_text, sanitize_url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "https://github.com/org/repo/actions/runs/123/job/456",
            "https://github.com/org/repo/actions/runs/123/job/456",
        ),
        (
            "https://gitlab.com/group/sub/project/-/pipelines/789",
            "https://gitlab.com/group/sub/project/-/pipelines/789",
        ),
        (
            "https://user:secret_pass@ci.example.com/runs/1",
            "https://ci.example.com/runs/1",
        ),
        (
            "https://ci.example.com/runs/1?token=abc123&page=2",
            "https://ci.example.com/runs/1?page=2",
        ),
        (
            "https://actions.githubusercontent.com/logs/123?sig=xyz&sv=2021",
            "https://actions.githubusercontent.com/logs/123",
        ),
        (
            "https://mybucket.s3.amazonaws.com/logs/job.txt?X-Amz-Signature=deadbeef",
            "https://mybucket.s3.amazonaws.com/logs/job.txt",
        ),
        (
            "https://github.com/MyOrgName/MyVeryLongRepositoryNameHere/actions/runs/9876543210/job/1234567890",
            "https://github.com/MyOrgName/MyVeryLongRepositoryNameHere/actions/runs/9876543210/job/1234567890",
        ),
        (
            "https://[::1]:8443/pipelines/42?private_token=glpat-123456",
            "https://[::1]:8443/pipelines/42",
        ),
    ],
)
def test_sanitize_url_preserves_clickable_url_and_strips_secrets(raw: str, expected: str) -> None:
    assert sanitize_url(raw) == expected


def test_redact_text_keeps_inline_urls_clickable() -> None:
    msg = (
        "See https://github.com/MyOrgName/MyVeryLongRepositoryNameHere/actions/runs/9876543210 "
        "and https://user:secret99@ci.example/runs/1?token=tok123 for details"
    )
    redacted = redact_text(msg)
    assert (
        "https://github.com/MyOrgName/MyVeryLongRepositoryNameHere/actions/runs/9876543210"
        in redacted
    )
    assert "https://[REDACTED]ci.example/runs/1?token=[REDACTED]" in redacted
    assert "secret99" not in redacted
    assert "tok123" not in redacted
