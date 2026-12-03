"""Stage filtering and failed-node-first rerun helpers for TestAgent."""

from __future__ import annotations

import re
from typing import Any

from asf.tools.ports import CommandSpec, SandboxResult

MAX_FAILED_NODES = 20
_FAILED_NODE_RE = re.compile(r"^FAILED\s+([^\s]+)", re.MULTILINE)


def is_pytest_argv(argv: tuple[str, ...]) -> bool:
    """True for bare ``pytest`` or ``python -m pytest`` invocations."""
    if not argv:
        return False
    exe = argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if exe == "pytest":
        return True
    return exe in ("python", "python3", "py") and list(argv[1:3]) == ["-m", "pytest"]


def select_stage_commands(
    commands: tuple[CommandSpec, ...], test_stage: str
) -> tuple[CommandSpec, ...]:
    """Filter configured commands by stage (never running ci-only in sandbox)."""
    if test_stage == "full":
        return _matching_stage(commands, "full") or commands
    if test_stage == "all":
        return _non_ci_commands(commands) or commands
    return _matching_stage(commands, "gate") or _non_ci_commands(commands) or commands


def _matching_stage(commands: tuple[CommandSpec, ...], stage: str) -> tuple[CommandSpec, ...]:
    return tuple(cmd for cmd in commands if cmd.stage == stage)


def _non_ci_commands(commands: tuple[CommandSpec, ...]) -> tuple[CommandSpec, ...]:
    return tuple(cmd for cmd in commands if cmd.stage != "ci-only")


def prepend_failed_nodes(
    commands: tuple[CommandSpec, ...],
    raw_nodes: Any,
    test_stage: str,
    max_commands: int,
) -> tuple[CommandSpec, ...]:
    """Prepend a targeted pytest command for previously failed node IDs."""
    nodes = _valid_failed_nodes(raw_nodes, test_stage)
    pytest_cmd = next((cmd for cmd in commands if is_pytest_argv(cmd.argv)), None)
    if not nodes or pytest_cmd is None:
        return commands
    rerun_spec = CommandSpec(
        argv=(*_pytest_base_prefix(pytest_cmd.argv), *nodes),
        timeout_seconds=pytest_cmd.timeout_seconds,
        output_limit_bytes=pytest_cmd.output_limit_bytes,
        stage="gate",
    )
    if rerun_spec.argv == pytest_cmd.argv:
        return commands
    return (rerun_spec, *commands[: max_commands - 1])


def _valid_failed_nodes(raw_nodes: Any, test_stage: str) -> list[str]:
    if test_stage != "gate" or not isinstance(raw_nodes, list):
        return []
    return [node for node in raw_nodes if isinstance(node, str) and "::" in node][
        :MAX_FAILED_NODES
    ]


def _pytest_base_prefix(argv: tuple[str, ...]) -> tuple[str, ...]:
    exe = argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    if exe in ("python", "python3", "py") and list(argv[1:3]) == ["-m", "pytest"]:
        return (argv[0], "-m", "pytest", "-q")
    return (argv[0], "-q")


def extract_failed_nodes(result: SandboxResult) -> list[str]:
    """Extract unique pytest failed node IDs from command outputs."""
    nodes: list[str] = []
    for item in result.commands:
        if item.skipped:
            continue
        for match in _FAILED_NODE_RE.findall(f"{item.stdout}\n{item.stderr}"):
            if match not in nodes:
                nodes.append(match)
    return nodes[:MAX_FAILED_NODES]
