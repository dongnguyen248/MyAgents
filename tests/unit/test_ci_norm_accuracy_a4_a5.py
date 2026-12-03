"""Tests for A4 (log normalization & real anonymized fixtures) and A5 (CODE accuracy)."""

from __future__ import annotations

from pathlib import Path

import pytest

from asf.orchestrator.ci_failure import (
    CiContextFacts,
    classify_ci_failure,
    normalize_ci_log,
)

_FIXTURES: list[tuple[str, str, str, tuple[str, ...]]] = [
    (
        "pytest_fail",
        "FAILED src/app.py::test_calc - AssertionError: 1 != 2",
        "CODE",
        ("src/app.py",),
    ),
    ("ruff_fail", "src/app.py:12:5: F401 `os` imported but unused", "CODE", ("src/app.py",)),
    ("mypy_fail", "src/app.py:8: error: Incompatible return value type", "CODE", ("src/app.py",)),
    (
        "tsc_fail",
        "apps/dashboard/src/App.tsx(14,3): error TS2322: Type 'string' is not assignable",
        "CODE",
        ("apps/dashboard/src/App.tsx",),
    ),
    (
        "npm_test_fail",
        "FAILED tests/unit/test_other.py::test_unrelated - AssertionError",
        "UNKNOWN",
        ("src/app.py",),
    ),
    (
        "runner_lost",
        "##[error]The runner has received a shutdown signal. runner lost",
        "INFRA",
        ("src/app.py",),
    ),
    (
        "pip_timeout",
        "pip._vendor.urllib3.exceptions.ReadTimeoutError: HTTPSConnectionPool",
        "INFRA",
        ("src/app.py",),
    ),
    (
        "npm_timeout",
        "npm ERR! network ETIMEDOUT connecting to registry.npmjs.org",
        "INFRA",
        ("src/app.py",),
    ),
    ("missing_secret", "Error: Missing environment variable API_SECRET", "ENV", ("src/app.py",)),
    (
        "yaml_invalid",
        "Invalid workflow file: .github/workflows/ci.yml#L12: yaml syntax error",
        "CONFIG",
        ("src/app.py",),
    ),
    ("disk_full", "OSError: [Errno 28] No space left on device", "INFRA", ("src/app.py",)),
    (
        "job_cancelled",
        "The operation was canceled. Job cancelled by concurrency",
        "INFRA",
        ("src/app.py",),
    ),
]


@pytest.mark.parametrize(("name", "log_line", "expected", "changed"), _FIXTURES)
def test_real_anonymized_fixtures_and_ansi_timestamp_invariance(
    name: str,
    log_line: str,
    expected: str,
    changed: tuple[str, ...],
) -> None:
    facts = CiContextFacts(changed_paths=changed)
    plain = classify_ci_failure([{"failureReason": "", "logTail": log_line}], facts)
    noisy_log = (
        f"2026-12-03T07:12:45.123456Z \x1b[31m##[group]Step\x1b[0m\n"
        f"2026-12-03T07:12:46.000Z Downloading... 10%\rDownloading... 100%\n"
        f"2026-12-03T07:12:47.000Z \x1b[31;1m::error::{log_line}\x1b[0m"
    )
    noisy = classify_ci_failure([{"failureReason": "", "logTail": noisy_log}], facts)
    assert plain.classification == expected, (
        f"{name}: expected {expected}, got {plain.classification}"
    )
    assert noisy.classification == plain.classification
    assert noisy.reason


def test_normalize_ci_log_strips_ansi_timestamps_markers_and_cr() -> None:
    raw = "2026-12-03T07:12:45.123Z \x1b[32m##[error]progress 10%\rprogress 100%\x1b[0m"
    assert normalize_ci_log(raw) == "progress 100%"


def test_code_only_when_test_imports_changed_module_transitively(tmp_path: Path) -> None:
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "core.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "mid.py").write_text("from pkg.core import X\n", encoding="utf-8")
    (tmp_path / "tests" / "unit" / "test_mid.py").write_text(
        "from pkg.mid import X\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "unit" / "test_flaky.py").write_text("import json\n", encoding="utf-8")

    # Test importing mid -> core (depth 2) => CODE
    hit = classify_ci_failure(
        [{"logTail": "FAILED tests/unit/test_mid.py::test_x - AssertionError"}],
        CiContextFacts(changed_paths=("src/pkg/core.py",), repo_root=tmp_path),
    )
    assert hit.classification == "CODE"
    assert "imports" in hit.reason.lower()

    # Unrelated test => UNKNOWN (or FLAKY if previously passed), NOT CODE
    miss = classify_ci_failure(
        [{"logTail": "FAILED tests/unit/test_flaky.py::test_y - AssertionError"}],
        CiContextFacts(
            changed_paths=("src/pkg/core.py",), repo_root=tmp_path, previously_passed=True
        ),
    )
    assert miss.classification == "FLAKY"
