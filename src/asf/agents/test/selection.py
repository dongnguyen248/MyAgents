"""Test-impact selection for gate runs: AST import scan, module mapping, and globs."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from asf.agents.test.stages import is_pytest_argv
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.ports import CommandSpec

_GLOBAL_TRIGGERS = (
    "pyproject.toml",
    "requirements.lock",
    "requirements*.txt",
    "conftest.py",
    "**/conftest.py",
    "package.json",
    ".github/*",
    ".github/workflows/*",
)
_MAX_SCOPED_TARGETS = 20
DEFAULT_TRANSITIVE_DEPTH = 2
MAX_TRANSITIVE_DEPTH = 4


@dataclass(frozen=True)
class SelectionResult:
    """Selected gate commands plus mode ('full' or 'scoped') and reasons."""

    commands: tuple[CommandSpec, ...]
    mode: str
    reasons: tuple[str, ...]
    selected_files: tuple[str, ...] = ()


def select_impacted_commands(
    commands: tuple[CommandSpec, ...],
    changes: ChangeSet,
    repo_root: Path | None,
    project_cfg: Mapping[str, Any] | None = None,
) -> SelectionResult:
    """Narrow gate commands by command ``paths`` and impacted Python tests."""
    if not commands or not changes.changes:
        return SelectionResult(commands, "full", ("empty-commands-or-changes",))
    if any(_is_global_trigger(c.path) for c in changes.changes):
        return SelectionResult(commands, "full", ("global-config-changed",))
    if _has_unparseable_python_change(changes.changes):
        return SelectionResult(commands, "full", ("unparseable-changed-python",))
    scoped_selection = _select_by_command_paths(commands, changes)
    if scoped_selection is not None:
        return scoped_selection
    default_cmds = tuple(c for c in commands if not c.paths)
    active_cmds = default_cmds or commands
    return _narrow_default_commands(active_cmds, changes, repo_root, project_cfg)


def _narrow_default_commands(
    commands: tuple[CommandSpec, ...],
    changes: ChangeSet,
    repo_root: Path | None,
    project_cfg: Mapping[str, Any] | None,
) -> SelectionResult:
    cfg = project_cfg or {}
    targets, reasons = _collect_targets(changes, repo_root, cfg)
    if not targets:
        return SelectionResult(commands, "full", ("no-narrow-targets-fallback",))
    scoped = _apply_targets(commands, targets)
    if scoped is None:
        return SelectionResult(commands, "full", ("non-pytest-commands-fallback",))
    return SelectionResult(scoped, "scoped", tuple(reasons), tuple(targets))


def _path_matches_any(path: str, patterns: tuple[str, ...]) -> bool:
    norm = path.replace("\\", "/").lstrip("./")
    for pat in patterns:
        if pat.endswith("/**"):
            prefix = pat[:-3]
            if norm == prefix or norm.startswith(f"{prefix}/"):
                return True
        if fnmatch(norm, pat):
            return True
    return False


def _matches_any_command(path: str, commands: tuple[CommandSpec, ...]) -> bool:
    return any(_path_matches_any(path, cmd.paths) for cmd in commands)


def _matched_scoped_commands(
    scoped_cmds: tuple[CommandSpec, ...],
    changed_paths: tuple[str, ...],
) -> tuple[CommandSpec, ...]:
    return tuple(
        c for c in scoped_cmds if any(_path_matches_any(p, c.paths) for p in changed_paths)
    )


def _select_by_command_paths(
    commands: tuple[CommandSpec, ...],
    changes: ChangeSet,
) -> SelectionResult | None:
    scoped_cmds = tuple(c for c in commands if c.paths)
    if not scoped_cmds:
        return None
    changed_paths = tuple(c.path.replace("\\", "/").lstrip("./") for c in changes.changes)
    matched_scoped = _matched_scoped_commands(scoped_cmds, changed_paths)
    if not matched_scoped:
        return None
    if all(_matches_any_command(p, scoped_cmds) for p in changed_paths):
        return SelectionResult(
            matched_scoped,
            "scoped",
            ("all-changes-matched-command-paths",),
            changed_paths[:_MAX_SCOPED_TARGETS],
        )
    default_cmds = tuple(c for c in commands if not c.paths)
    return SelectionResult(
        (*default_cmds, *matched_scoped),
        "full",
        ("mixed-changes-include-path-commands",),
    )


def _has_unparseable_python_change(changes: tuple[FileChange, ...] | list[FileChange]) -> bool:
    for change in changes:
        if change.path.endswith(".py") and change.content is not None:
            try:
                ast.parse(change.content)
            except SyntaxError:
                return True
    return False


def _is_global_trigger(path: str) -> bool:
    norm = path.replace("\\", "/").removeprefix("./")
    return any(fnmatch(norm, pat) for pat in _GLOBAL_TRIGGERS)


def _collect_targets(
    changes: ChangeSet,
    repo_root: Path | None,
    project_cfg: Mapping[str, Any],
) -> tuple[list[str], list[str]]:
    targets: list[str] = []
    reasons: list[str] = []
    depth = _transitive_depth_of(project_cfg)
    _collect_glob_targets(changes.changes, project_cfg.get("testSelection"), targets, reasons)
    for change in changes.changes:
        norm = change.path.replace("\\", "/").lstrip("./")
        if _is_python_test_file(norm, change):
            _add_unique(targets, norm)
            _add_unique(reasons, f"changed-test:{norm}")
        elif norm.endswith(".py"):
            _collect_python_dependents(norm, repo_root, (targets, reasons), depth)
    return targets[:_MAX_SCOPED_TARGETS], reasons


def _transitive_depth_of(project_cfg: Mapping[str, Any]) -> int:
    raw = project_cfg.get("testSelection")
    val = raw.get("transitiveDepth") if isinstance(raw, Mapping) else None
    if val is None:
        val = project_cfg.get("testSelectionDepth")
    if type(val) is int and 1 <= val <= MAX_TRANSITIVE_DEPTH:
        return val
    return DEFAULT_TRANSITIVE_DEPTH


def _collect_glob_targets(
    changes: tuple[FileChange, ...] | list[FileChange],
    raw_map: Any,
    targets: list[str],
    reasons: list[str],
) -> None:
    if not isinstance(raw_map, Mapping):
        return
    for change in changes:
        norm = change.path.replace("\\", "/").lstrip("./")
        _match_glob_entries(norm, raw_map, targets, reasons)


def _match_glob_entries(
    norm_path: str,
    raw_map: Mapping[Any, Any],
    targets: list[str],
    reasons: list[str],
) -> None:
    for pattern, mapped in raw_map.items():
        if not (
            isinstance(pattern, str) and isinstance(mapped, list) and fnmatch(norm_path, pattern)
        ):
            continue
        for target in mapped:
            if isinstance(target, str) and target.strip():
                _add_unique(targets, target.strip())
        _add_unique(reasons, f"glob:{pattern}")


def _is_python_test_file(norm_path: str, change: FileChange) -> bool:
    name = norm_path.rsplit("/", 1)[-1]
    if not (name.startswith("test_") and name.endswith(".py")):
        return False
    if change.content is None:
        return True
    return _has_test_functions(change.content)


def _has_test_functions(source: str) -> bool:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            return True
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            return True
    return False


def _collect_python_dependents(
    norm_path: str,
    repo_root: Path | None,
    out: tuple[list[str], list[str]],
    depth: int = DEFAULT_TRANSITIVE_DEPTH,
) -> None:
    if repo_root is None or not repo_root.is_dir():
        return
    tests_dir = repo_root / "tests"
    if not tests_dir.is_dir():
        return
    stem = Path(norm_path).stem
    module_name = _module_dotted_name(norm_path)
    impacted = _expand_transitive_modules(module_name, repo_root, depth) if module_name else set()
    for test_file in sorted(tests_dir.rglob("test_*.py")):
        _match_test_file(test_file, repo_root, (stem, impacted), out)


def _match_test_file(
    test_file: Path,
    repo_root: Path,
    criteria: tuple[str, set[str]],
    out: tuple[list[str], list[str]],
) -> None:
    stem, impacted = criteria
    targets, reasons = out
    rel = test_file.relative_to(repo_root).as_posix()
    if test_file.stem == f"test_{stem}" or test_file.stem.startswith(f"test_{stem}_"):
        _add_unique(targets, rel)
        _add_unique(reasons, f"name-match:{rel}")
    elif impacted and any(_file_imports_module(test_file, mod) for mod in impacted):
        _add_unique(targets, rel)
        _add_unique(reasons, f"ast-import:{rel}")


def _expand_transitive_modules(root_module: str, repo_root: Path, max_depth: int) -> set[str]:
    impacted: set[str] = {root_module}
    src_dir = repo_root / "src"
    if not src_dir.is_dir() or max_depth <= 1:
        return impacted
    src_files = sorted(src_dir.rglob("*.py"))
    frontier = {root_module}
    for _ in range(max_depth - 1):
        next_frontier: set[str] = set()
        for path in src_files:
            rel = path.relative_to(repo_root).as_posix()
            mod = _module_dotted_name(rel)
            if mod and mod not in impacted and any(_file_imports_module(path, f) for f in frontier):
                next_frontier.add(mod)
        if not next_frontier:
            break
        impacted |= next_frontier
        frontier = next_frontier
    return impacted


def _module_dotted_name(norm_path: str) -> str:
    if norm_path.startswith("src/"):
        norm_path = norm_path[4:]
    if not norm_path.endswith(".py"):
        return ""
    parts = norm_path[:-3].split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _file_imports_module(path: Path, module_name: str) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, SyntaxError):
        return False
    return any(_node_imports_module(node, module_name) for node in ast.walk(tree))


def _node_imports_module(node: ast.AST, module_name: str) -> bool:
    if isinstance(node, ast.Import):
        return any(
            alias.name == module_name or alias.name.startswith(f"{module_name}.")
            for alias in node.names
        )
    if isinstance(node, ast.ImportFrom) and node.module:
        return node.module == module_name or module_name.startswith(f"{node.module}.")
    return False


def _apply_targets(
    commands: tuple[CommandSpec, ...], targets: list[str]
) -> tuple[CommandSpec, ...] | None:
    if not all(is_pytest_argv(cmd.argv) for cmd in commands):
        return None
    py_targets = [t for t in targets if t.endswith(".py") or t.startswith("tests")]
    if not py_targets:
        return None
    base = commands[0]
    prefix = _pytest_prefix(base.argv)
    return (
        CommandSpec(
            argv=(*prefix, *py_targets),
            timeout_seconds=base.timeout_seconds,
            output_limit_bytes=base.output_limit_bytes,
            stage=base.stage,
        ),
    )


def _pytest_prefix(argv: tuple[str, ...]) -> tuple[str, ...]:
    exe = argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if exe in ("python", "python3", "py") and list(argv[1:3]) == ["-m", "pytest"]:
        return (argv[0], "-m", "pytest", "-q")
    return (argv[0], "-q")


def _add_unique(items: list[str], value: str) -> None:
    if value not in items:
        items.append(value)
