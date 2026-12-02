"""Standard artifact and configuration filenames."""

from __future__ import annotations

from typing import Final

# Specification markdown artifact filename (filename, artifact)
SPEC_ARTIFACT_FILENAME: Final[str] = "SPEC.md"

# Implementation plan markdown artifact filename (filename, artifact)
PLAN_ARTIFACT_FILENAME: Final[str] = "PLAN.md"

# Task breakdown markdown artifact filename (filename, artifact)
TASK_ARTIFACT_FILENAME: Final[str] = "TASK.md"

# Code changeset JSON artifact filename (filename, artifact)
CODE_ARTIFACT_FILENAME: Final[str] = "CODE.json"

# Persisted model settings filename (filename, config)
MODEL_SETTINGS_FILENAME: Final[str] = "model-settings.json"

# Persisted named LLM profiles filename (filename, config)
LLM_PROFILES_FILENAME: Final[str] = "llm-profiles.json"

# Persisted hosting tokens filename (filename, config)
HOSTING_TOKENS_FILENAME: Final[str] = "hosting-tokens.json"

# Backend rotating log filename (filename, logging)
LOG_FILENAME: Final[str] = "asf.log"
