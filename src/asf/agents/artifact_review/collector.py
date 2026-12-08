"""Shared finding collector and markdown helpers for mechanical checks."""

from __future__ import annotations

import re
from dataclasses import dataclass

from asf.agents.artifact_review.prompts import Category, Finding, Severity
from asf.contracts.models import Artifact

MAX_MECHANICAL_FINDINGS = 20
REQ_ID_PATTERN = re.compile(r"\bREQ-\d+\b")


@dataclass(frozen=True)
class Issue:
    severity: Severity
    category: Category
    location: str
    problem: str
    required_change: str


class Collector:
    def __init__(self) -> None:
        self.findings: list[Finding] = []

    def add(self, issue: Issue) -> None:
        if len(self.findings) >= MAX_MECHANICAL_FINDINGS:
            return
        self.findings.append(
            Finding(
                id=f"M-{len(self.findings) + 1:03d}",
                severity=issue.severity,
                category=issue.category,
                location=issue.location,
                problem=issue.problem,
                required_change=issue.required_change,
                source="mechanical",
            )
        )


def markdown_text(artifact: Artifact) -> str:
    """The markdown body of a SPEC/PLAN-style artifact ("" if absent)."""
    if isinstance(artifact.content, dict):
        text = artifact.content.get("text")
        return text if isinstance(text, str) else ""
    if isinstance(artifact.content, str):
        return artifact.content
    return ""


def requirement_ids(text: str) -> list[str]:
    """Requirement ids (REQ-<n>) in order of first appearance."""
    return list(dict.fromkeys(REQ_ID_PATTERN.findall(text)))
