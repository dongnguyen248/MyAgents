"""Execute a sandbox command and its optional pytest fallback."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace

from asf.common.constants.testing import PYTEST_NO_TESTS_EXIT_CODE
from asf.tools.ports import CommandResult, CommandSpec
from asf.tools.sandbox_python import is_bare_python

CommandRunner = Callable[[CommandSpec, Mapping[str, str]], CommandResult]


def _run_with_fallback(
    spec: CommandSpec, env: Mapping[str, str], run_one: CommandRunner
) -> tuple[CommandResult, CommandSpec]:
    outcome = run_one(spec, env)
    if outcome.timed_out or outcome.exit_code != PYTEST_NO_TESTS_EXIT_CODE:
        return outcome, spec
    if spec.pytest_no_tests_fallback is None:
        return outcome, spec
    fallback = replace(spec, argv=spec.pytest_no_tests_fallback, pytest_no_tests_fallback=None)
    return replace(run_one(fallback, env), pytest_fallback_used=True), fallback


def _interpreter(spec: CommandSpec, env: Mapping[str, str], run_one: CommandRunner) -> str:
    probe = CommandSpec(argv=(spec.argv[0], "-c", "import sys; print(sys.executable)"))
    result = run_one(probe, env)
    if result.exit_code != 0:
        return "probe failed"
    return result.stdout.strip()


def execute_sandbox_command(
    spec: CommandSpec, env: Mapping[str, str], run_one: CommandRunner, source: str
) -> CommandResult:
    outcome, executed = _run_with_fallback(spec, env, run_one)
    if outcome.exit_code == 0 or not is_bare_python(executed.argv[0]):
        return outcome
    interpreter = _interpreter(executed, env, run_one)
    if interpreter == "probe failed":
        source = "unknown"
    return replace(outcome, interpreter=interpreter, interpreter_source=source)
