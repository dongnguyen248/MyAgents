"""V5 hermetic guard: ensure no test reads local projects/myagent.yaml or leaks ASF_* env."""

from __future__ import annotations

import os
import re
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parents[1]
_LOCAL_MYAGENT_RE = re.compile(r"projects[/\\\\]myagent\.yaml")


def test_no_test_reads_local_myagent_yaml_outside_tmp_path() -> None:
    offenders: list[str] = []
    for py_file in sorted(_TESTS_DIR.rglob("*.py")):
        if py_file.name == Path(__file__).name:
            continue
        for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), start=1):
            if _LOCAL_MYAGENT_RE.search(line) and "projects_dir" not in line:
                offenders.append(f"{py_file.relative_to(_TESTS_DIR)}:{lineno}: {line.strip()}")
    assert offenders == [], f"Non-hermetic myagent.yaml references found: {offenders}"


def test_hermetic_env_guard_isolates_asf_dirs_and_clears_secrets() -> None:
    assert os.environ["ASF_PROJECTS_DIR"].endswith("_hermetic_projects")
    assert os.environ["ASF_DATA_DIR"].endswith("_hermetic_data")
    assert "ASF_OPERATOR_TOKEN" not in os.environ
