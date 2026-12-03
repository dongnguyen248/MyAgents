"""Select bounded pytest targets from the reviewed change set."""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import PurePosixPath

from asf.agents._shared.paths import check_denied_paths, validate_relative_path
from asf.common.constants.limits import MAX_FILE_SIZE_BYTES
from asf.common.constants.testing import PYTEST_SAFE_SELECTION_FLAGS
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.ports import CommandSpec


def is_pytest_command(argv: tuple[str, ...]) -> bool:
    if not argv:
        return False
    exe = argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    if exe.endswith(".exe"):
        exe = exe[:-4]
    if exe == "pytest":
        return True
    return exe in ("python", "python3", "py") and list(argv[1:3]) == ["-m", "pytest"]


def _selection_safe(argv: tuple[str, ...]) -> bool:
    if not is_pytest_command(argv):
        return False
    if "/" in argv[0] or "\\" in argv[0]:
        return False
    executable = argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    offset = 1 if executable == "pytest" else 3
    return all(arg in PYTEST_SAFE_SELECTION_FLAGS for arg in argv[offset:])


def _has_test_functions(content: str) -> bool:
    try:
        if len(content.encode("utf-8")) > MAX_FILE_SIZE_BYTES:
            return False
        tree = ast.parse(content)
    except (SyntaxError, ValueError, UnicodeEncodeError):
        return False
    for node in tree.body:
        if _is_test_function(node):
            return True
        if (
            isinstance(node, ast.ClassDef)
            and node.name.startswith("Test")
            and any(_is_test_function(member) for member in node.body)
        ):
            return True
    return False


def _is_test_function(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
        "test_"
    )


def _test_path(change: FileChange) -> str | None:
    path = change.path
    if change.operation == "delete" or change.content is None:
        return None
    if ":" in path or validate_relative_path(path) or check_denied_paths(path):
        return None
    name = PurePosixPath(path).name
    if not name.endswith(".py") or not (name.startswith("test_") or name.endswith("_test.py")):
        return None
    if not _has_test_functions(change.content):
        return None
    return path


def _is_test_candidate(change: FileChange) -> bool:
    if change.operation == "delete" or not change.path.endswith(".py"):
        return False
    name = PurePosixPath(change.path).name
    return name.startswith("test_") or name.endswith("_test.py")


def _test_paths(changes: ChangeSet) -> tuple[str, ...]:
    candidates = [change for change in changes.changes if _is_test_candidate(change)]
    paths = [_test_path(change) for change in candidates]
    if any(path is None for path in paths):
        return ()
    return tuple(path for path in paths if path is not None)


def select_targeted_commands(
    commands: tuple[CommandSpec, ...], changes: ChangeSet
) -> tuple[CommandSpec, ...] | None:
    """Narrow a simple pytest command only when changed tests can be identified."""
    if len(commands) != 1 or not _selection_safe(commands[0].argv):
        return None
    paths = _test_paths(changes)
    if not paths:
        return None
    return (
        replace(
            commands[0],
            argv=(*commands[0].argv, "--", *paths),
            pytest_no_tests_fallback=commands[0].argv,
        ),
    )
