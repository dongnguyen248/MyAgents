"""Preflight check for the sandbox Python test interpreter."""

from __future__ import annotations

import re
import socket
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from asf.agents._shared.security import redact_text
from asf.state_machine.machine import apply
from asf.state_machine.triggers import Trigger
from asf.tools.changeset import ChangeSet
from asf.tools.ports import CommandSpec, SandboxPort

if TYPE_CHECKING:
    from asf.orchestrator.engine import Orchestrator
    from asf.orchestrator.execution import WorkflowExecution

_PYTHON_EXEC_NAMES = frozenset({"python", "python3", "py", "pytest"})
_MISSING_MOD_RE = re.compile(r"No module named\s+['\"]?([A-Za-z0-9_.]+)")


def argv_commands(test_commands: Sequence[Any]) -> tuple[tuple[str, ...], ...]:
    """Reduce configured test commands to argv tuples.

    A project may configure a command as a bare argv list or, once it sets a
    timeout or stage, as ``{"argv": [...], "timeoutSeconds": N, "stage": ...}``.
    """
    argvs: list[tuple[str, ...]] = []
    for entry in test_commands:
        argv = entry.get("argv") if isinstance(entry, Mapping) else entry
        if isinstance(argv, (list, tuple)) and argv and all(isinstance(p, str) for p in argv):
            argvs.append(tuple(argv))
    return tuple(argvs)


def _uses_pytest(test_commands: Sequence[Any]) -> bool:
    for argv in argv_commands(test_commands):
        exe = argv[0].rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
        if exe in _PYTHON_EXEC_NAMES and ("pytest" in argv or exe == "pytest"):
            return True
    return False


def _missing_modules_from(output: str) -> list[str]:
    seen: list[str] = []
    for match in _MISSING_MOD_RE.finditer(output):
        mod = match.group(1).split(".")[0]
        if mod not in seen:
            seen.append(mod)
    return seen


def _format_missing_modules(interpreter: str, output: str) -> str:
    missing = _missing_modules_from(output)
    if not missing:
        return ""
    mods = ", ".join(missing)
    msg = (
        f"Missing Python modules in sandbox interpreter ({interpreter}): {mods}. "
        "Install project extras or set configuration.sandboxPython."
    )
    return redact_text(msg)


def check_sandbox_python_preflight(
    sandbox: SandboxPort,
    test_commands: Sequence[Any],
    *,
    ref: str = "HEAD",
) -> tuple[bool, str]:
    """Verify the sandbox Python interpreter can collect pytest without missing modules."""
    if not _uses_pytest(test_commands):
        return True, ""
    # ChangeSet requires >= 1 change for agent outputs; preflight runs read-only.
    empty_changes = ChangeSet.model_construct(changes=[])
    result = sandbox.run(
        [
            CommandSpec(argv=("python", "-c", "import sys; print(sys.executable)")),
            CommandSpec(argv=("python", "-m", "pytest", "--collect-only", "-q")),
        ],
        empty_changes,
        ref,
        fail_fast=False,
    )
    interpreter = result.commands[0].stdout.strip() if result.commands else "unknown"
    collect = result.commands[1] if len(result.commands) > 1 else None
    if collect is None or collect.exit_code == 0:
        return True, ""
    msg = _format_missing_modules(interpreter, f"{collect.stdout}\n{collect.stderr}")
    return (False, msg) if msg else (True, "")


def escalate_sandbox_env_preflight(
    engine: Orchestrator,
    run: WorkflowExecution,
    message: str,
) -> None:
    """Escalate a run to TEST_ESCALATED with reason ENV_FAILURE before burning tokens."""
    run.state = apply(engine._graph, run.state, Trigger.ESCALATE)
    engine._event(
        run,
        "WORKFLOW_ESCALATED",
        redact_text(message),
        metadata={"reason": "ENV_FAILURE"},
    )


def check_provider_reachable(base_url: str, *, timeout: float = 1.5) -> tuple[bool, str]:
    """Verify the configured model provider endpoint accepts TCP connections."""
    parsed = urlparse(base_url)
    host = parsed.hostname
    if not host:
        return True, ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except OSError:
        return False, f"provider unreachable at {host}:{port}"
