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

# Default protected config globs for pre-review static gate (patterns, security)
DEFAULT_PROTECTED_CONFIG_PATHS: Final[tuple[str, ...]] = (
    "pyproject.toml",
    "ruff.toml",
    "mypy.ini",
    ".code-structure-baseline.json",
    "projects/*.yaml",
)

# Implicit config globs per static-check tool name (tool -> patterns, security)
IMPLICIT_TOOL_CONFIG_PATHS: Final[dict[str, tuple[str, ...]]] = {
    "tsc": ("tsconfig*.json",),
    "eslint": (".eslintrc*", "eslint.config.*"),
    "ruff": ("ruff.toml", ".ruff.toml", "pyproject.toml"),
    "mypy": ("mypy.ini", ".mypy.ini", "setup.cfg", "pyproject.toml"),
    "check_code_structure.py": (
        ".code-structure-baseline.json",
        "scripts/check_code_structure.py",
    ),
    "npm": ("package.json",),
}
