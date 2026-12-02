from __future__ import annotations

import pytest

from asf.agents._shared import security
from asf.agents.test import agent as test_agent


@pytest.mark.parametrize(
    "path_text",
    [
        "Cannot create 'apps/dashboard/src/features/commandlog/log/.gitkeep': exists",
        "apps/dashboard/src/features/commandLogFeed/components/CommandLogDetailPanel.tsx",
        "src/features/command-log-feed/components/command-log-detail-panel.ts",
    ],
)
def test_redact_text_preserves_long_file_paths(path_text: str) -> None:
    assert security.redact_text(path_text) == path_text
    assert test_agent._redact(path_text) == path_text


@pytest.mark.parametrize(
    "secret_text",
    [
        "token=AKIAIOSFODNN7EXAMPLE",
        "aws_secret=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "Authorization: Bearer fake_token_value_1234567890abcdef",
        "url=postgres://appuser:s3cr3tPassw0rd@db.example.com:5432/app",
        "jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature_part_here",
        "-----BEGIN RSA PRIVATE KEY-----",
    ],
)
def test_redact_text_still_redacts_real_secrets(secret_text: str) -> None:
    redacted = security.redact_text(secret_text)
    assert "[REDACTED]" in redacted
    assert test_agent._redact(secret_text) == redacted


def test_redaction_spans_merges_overlapping_matches() -> None:
    spans = security.redaction_spans("auth=postgres://user:secretpass@host:5432/db")
    assert len(spans) == 1
