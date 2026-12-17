from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SERVICE_DIR = _ROOT / "src" / "asf" / "api" / "service"


def _module_name_for(path: Path) -> str:
    if path.name == "__init__.py":
        return "asf.api.service"
    return f"asf.api.service.{path.stem}"


def _intra_package_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    deps: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "asf.api.service":
                deps.add("asf.api.service")
            elif node.module.startswith("asf.api.service."):
                parts = node.module.split(".")
                deps.add(".".join(parts[:4]))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "asf.api.service":
                    deps.add("asf.api.service")
                elif alias.name.startswith("asf.api.service."):
                    parts = alias.name.split(".")
                    deps.add(".".join(parts[:4]))
    return deps


def test_service_init_has_no_noqa_e402() -> None:
    init_text = (_SERVICE_DIR / "__init__.py").read_text(encoding="utf-8")
    e402_lines = [
        line.strip()
        for line in init_text.splitlines()
        if "noqa: E402" in line or "noqa:E402" in line
    ]
    assert e402_lines == []


def test_service_package_has_no_import_cycles() -> None:
    graph = {
        _module_name_for(path): _intra_package_imports(path)
        for path in sorted(_SERVICE_DIR.glob("*.py"))
    }
    cycles: list[tuple[str, str]] = []
    for mod, deps in graph.items():
        for dep in deps:
            if dep != mod and mod in graph.get(dep, set()):
                cycles.append((mod, dep))
    assert cycles == []


@pytest.mark.parametrize(
    "module_name",
    [
        "asf.api.service.commands",
        "asf.api.service.driver",
        "asf.api.service.queries",
        "asf.api.service.queue",
        "asf.api.service.discovery_watch",
        "asf.api.service.escalation_ops",
        "asf.api.service.now_activity",
        "asf.api.service",
    ],
)
def test_submodules_import_cleanly_in_fresh_interpreter(module_name: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", f"import {module_name}"],
        cwd=str(_ROOT),
        env={"PYTHONPATH": str(_ROOT / "src")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_reexports_and_logger_identity_preserved() -> None:
    import asf.api.service as service_pkg
    import asf.api.service._shared as service_shared

    assert service_pkg.logger.name == "asf.api.service"
    for name in (
        "logger",
        "MetricsProtocol",
        "ProjectConflictError",
        "ProjectExistsError",
        "ProjectNotFoundError",
        "COMPLEX_REQUIREMENT_CHARS",
        "SPLIT_REQUIREMENT_CHARS",
        "_DECISIONS",
        "_TERMINAL_STAGES",
        "_iso",
        "_parse_iso",
        "_camelize",
    ):
        assert getattr(service_pkg, name) is getattr(service_shared, name)
    assert hasattr(service_pkg, "FactoryService")
