"""Canonical artifact type identifiers."""

from __future__ import annotations

from typing import Final

# Specification artifact type (type, artifact)
ARTIFACT_SPEC: Final[str] = "SPEC"

# Implementation plan artifact type (type, artifact)
ARTIFACT_PLAN: Final[str] = "PLAN"

# Task breakdown artifact type (type, artifact)
ARTIFACT_TASK: Final[str] = "TASK"

# Code changeset artifact type (type, artifact)
ARTIFACT_CODE: Final[str] = "CODE"

# Test execution report artifact type (type, artifact)
ARTIFACT_TEST_REPORT: Final[str] = "TEST_REPORT"

# Code/artifact review artifact type (type, artifact)
ARTIFACT_REVIEW: Final[str] = "REVIEW"
