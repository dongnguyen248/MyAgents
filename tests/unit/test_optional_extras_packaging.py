from __future__ import annotations

import ast
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTS_ROOT = REPO_ROOT / "tests"


def _top_level_imports(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: list[tuple[int, str]] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append((node.lineno, node.module))
    return imports


def test_requirements_dev_includes_api_and_mariadb_extras() -> None:
    content = (REPO_ROOT / "requirements-dev.txt").read_text(encoding="utf-8").strip()
    assert "-e .[dev,api,mariadb]" in content.splitlines()


def test_core_workspace_tests_do_not_depend_on_api_package() -> None:
    for rel in (
        "src/asf/tools/workspace_binding.py",
        "tests/integration/test_fix_no_progress_git.py",
    ):
        imports = [mod for _, mod in _top_level_imports(REPO_ROOT / rel)]
        assert not any(mod.startswith("asf.api") for mod in imports), rel


def test_api_and_driver_test_files_guard_optional_imports() -> None:
    optional_prefixes = ("fastapi", "httpx", "pymysql", "asf.api")
    for path in sorted(TESTS_ROOT.rglob("*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        imports = _top_level_imports(path)
        flagged = [ln for ln, mod in imports if mod.startswith(optional_prefixes)]
        if not flagged:
            continue
        assert "pytest.importorskip(" in text, f"{path.relative_to(REPO_ROOT)} missing importorskip"


def test_pyproject_shows_skip_reasons_and_strict_markers() -> None:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    opts = data["tool"]["pytest"]["ini_options"]
    addopts = opts.get("addopts", "")
    assert "-rs" in addopts
    assert "--strict-markers" in addopts
