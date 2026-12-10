from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from asf.common.constants.limits import (
    DEFAULT_COMMAND_TIMEOUT_SECONDS,
    MAX_COMMAND_OUTPUT_BYTES,
)
from asf.tools.changeset import ChangeSet

__all__ = [
    "CommandSpec",
    "CommandResult",
    "SandboxResult",
    "RepositoryPort",
    "SandboxPort",
    "RepositoryError",
    "FileTooLargeError",
    "FileNotFoundInRepository",
    "SandboxError",
    "CommandTimeoutError",
]


@dataclass(frozen=True)
class CommandObservation:
    index: int
    phase: Literal["start", "end"]
    exit_code: int | None = None
    duration_ms: int | None = None
    timed_out: bool = False
    skipped: bool = False
    error_code: str | None = None


@dataclass(frozen=True)
class FileTiming:
    at: datetime
    duration_ms: int | None = None


@dataclass(frozen=True)
class FileObservation:
    path: str
    operation: Literal["create", "modify", "delete"]
    phase: Literal["start", "end", "moment"]
    error_code: str | None = None
    lines_added: int | None = None
    lines_removed: int | None = None
    timing: FileTiming | None = None


@dataclass(frozen=True)
class MapCommandCallback:
    callback: Callable[[CommandObservation], None]

    def __call__(self, observation: CommandObservation) -> None:
        self.callback(observation)


@dataclass(frozen=True)
class MapFileCallback:
    callback: Callable[[FileObservation], None]
    moment_factory: Callable[[str], Callable[[FileObservation], None] | None] | None = None

    def __call__(self, observation: FileObservation) -> None:
        self.callback(observation)

    def for_moment(self, path: str) -> Callable[[FileObservation], None] | None:
        if self.moment_factory is not None:
            return self.moment_factory(path)
        return self


@dataclass(frozen=True)
class SandboxRunOptions:
    """Execution options for sandbox runs beyond the 4-param port signature."""

    fail_fast: bool = True
    step_timeout_seconds: int | None = None
    on_progress: Callable[[dict[str, Any]], None] | None = None
    progress_interval_seconds: float = 15.0
    cancel_event: Any = None
    on_command: Callable[[CommandObservation], None] | None = None
    on_file: Callable[[FileObservation], None] | None = None


@dataclass(frozen=True)
class CommandSpec:
    """Specification for a single command to run in the sandbox."""

    argv: tuple[str, ...]
    timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS
    output_limit_bytes: int = MAX_COMMAND_OUTPUT_BYTES
    stage: str = "gate"
    cwd: str | None = None
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class CommandResult:
    """Result of a single command execution."""

    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    # True when the command never ran: an earlier command failed
    # and the sandbox was in fail-fast mode. exit_code is -1 then.
    skipped: bool = False
    interpreter: str = ""
    interpreter_source: str = ""
    missing_modules: tuple[str, ...] = ()
    missing_modules_truncated: bool = False


@dataclass(frozen=True)
class AppliedRelabel:
    """A change whose operation label was rewritten while applying it."""

    path: str
    from_operation: str
    to_operation: str


@dataclass(frozen=True)
class SandboxResult:
    """Aggregate result of running multiple commands in a sandbox."""

    commands: tuple[CommandResult, ...]
    relabels: tuple[AppliedRelabel, ...] = ()


class RepositoryError(Exception):
    """Base exception for repository port errors."""

    def __init__(self, message: str, *, path: str | None = None, ref: str | None = None) -> None:
        super().__init__(message)
        self.path = path
        self.ref = ref


class FileTooLargeError(RepositoryError):
    """Raised when a file exceeds the maximum allowed size for reading."""

    def __init__(self, path: str, ref: str, max_bytes: int) -> None:
        super().__init__(
            f"File '{safe_path_label(path)}' exceeds maximum size of {max_bytes} bytes",
            path=path,
            ref=ref,
        )
        self.max_bytes = max_bytes


class FileNotFoundInRepository(RepositoryError):
    """Raised when a file does not exist at the given ref."""

    def __init__(self, path: str, ref: str) -> None:
        super().__init__(
            f"File '{safe_path_label(path)}' not found",
            path=path,
            ref=ref,
        )


def safe_command_name(value: str) -> str:
    from asf.tools.map_label_policy import load_label_policy

    return load_label_policy({}).command(value)


def safe_path_label(value: str) -> str:
    from asf.tools.map_label_policy import load_label_policy

    return load_label_policy({}).file(value, None)


@dataclass(frozen=True)
class SandboxFailure:
    """Where and how a sandbox operation failed: the cause chain that
    travels with a SandboxError instead of being flattened away.

    Only the command NAME (argv[0]) is ever recorded — never the full
    argv, which may carry secrets in its arguments.
    """

    phase: str
    exception_type: str
    command_name: str | None = None
    cwd: Path | None = None
    errno: int | None = None
    elapsed_ms: int | None = None

    def details(self) -> dict[str, Any]:
        """The flat, JSON-safe details dict for an agent error."""
        details: dict[str, Any] = {
            "phase": self.phase,
            "exceptionType": self.exception_type,
        }
        if self.errno is not None:
            details["errno"] = self.errno
        if self.command_name is not None:
            details["commandName"] = safe_command_name(self.command_name)
        if self.cwd is not None:
            details["cwd"] = safe_path_label(str(self.cwd))
            details["cwdExists"] = self.cwd.is_dir()
        if self.elapsed_ms is not None:
            details["elapsedMs"] = self.elapsed_ms
        return details


def _safe_sandbox_message(
    message: str, command: CommandSpec | None, cwd: object, details: dict[str, Any] | None
) -> str:
    if isinstance(cwd, str) and cwd:
        message = message.replace(cwd, safe_path_label(cwd))
    command_name = details.get("commandName") if details is not None else None
    names = (command_name, command.argv[0] if command and command.argv else None)
    for name in names:
        if isinstance(name, str) and name:
            message = message.replace(name, safe_command_name(name))
    return message


class SandboxError(Exception):
    """Base exception for sandbox port errors."""

    def __init__(
        self,
        message: str,
        *,
        command: CommandSpec | None = None,
        details: dict[str, Any] | None = None,
        failure: SandboxFailure | None = None,
    ) -> None:
        raw_cwd = details.get("cwd") if details is not None else None
        if failure is not None and failure.cwd is not None:
            raw_cwd = str(failure.cwd)
        super().__init__(_safe_sandbox_message(message, command, raw_cwd, details))
        self.command = command
        if details is not None:
            self.details: dict[str, Any] = dict(details)
            if isinstance(raw_cwd, str):
                self.details["cwd"] = safe_path_label(raw_cwd)
            name = self.details.get("commandName")
            if isinstance(name, str):
                self.details["commandName"] = safe_command_name(name)
        elif failure is not None:
            self.details = failure.details()
        else:
            self.details = {}


def missing_working_directory(root: Path, command: CommandSpec) -> SandboxError:
    """The spawn working directory is gone — a distinct start failure."""
    name = command.argv[0] if command.argv else None
    return SandboxError(
        f"Working directory does not exist: {safe_path_label(str(root))} "
        "(it may have been moved or removed; one possible cause is "
        "antivirus software)",
        command=command,
        failure=SandboxFailure("start", "SandboxError", command_name=name, cwd=root, elapsed_ms=0),
    )


def spawn_failure(
    error: OSError, command: CommandSpec, root: Path, elapsed_ms: int
) -> SandboxError:
    """A process that could not be started, with the OS cause attached."""
    name = safe_command_name(command.argv[0] if command.argv else "")
    return SandboxError(
        f"Could not run command {name!r}: {type(error).__name__}",
        command=command,
        failure=SandboxFailure(
            "start",
            type(error).__name__,
            command_name=name or None,
            cwd=root,
            errno=error.errno,
            elapsed_ms=elapsed_ms,
        ),
    )


def capture_failure(command: CommandSpec, root: Path, elapsed_ms: int) -> SandboxError:
    """A started process whose output pipes could not be read."""
    name = safe_command_name(command.argv[0] if command.argv else "")
    return SandboxError(
        f"Could not capture output of {name!r}",
        command=command,
        failure=SandboxFailure(
            "collect",
            "SandboxError",
            command_name=name or None,
            cwd=root,
            elapsed_ms=elapsed_ms,
        ),
    )


class SandboxApplyError(SandboxError):
    """A change set failed validation against the working tree.

    Deterministic: the same change set against the same tree fails
    identically on every retry, so agents report it under a
    non-retryable code instead of SANDBOX_ERROR.
    """


class CommandTimeoutError(SandboxError):
    """Raised when a command exceeds its timeout."""

    def __init__(self, command: CommandSpec) -> None:
        name = safe_command_name(command.argv[0] if command.argv else "")
        super().__init__(
            f"Command timed out after {command.timeout_seconds}s: {name}",
            command=command,
            failure=SandboxFailure(
                "run",
                "CommandTimeoutError",
                command_name=name or None,
                elapsed_ms=command.timeout_seconds * 1000,
            ),
        )


class RepositoryPort(Protocol):
    """Read-only port for accessing repository files at a given ref."""

    def list_tree(self, ref: str, prefix: str = "") -> tuple[str, ...]:
        """List all file paths under prefix at the given ref."""
        ...

    def read_file(self, path: str, ref: str, max_bytes: int = 256_000) -> str:
        """Read a file's content at the given ref, up to max_bytes.

        Raises:
            FileNotFoundInRepository: if the file does not exist.
            FileTooLargeError: if the file exceeds max_bytes.
        """
        ...


class SandboxPort(Protocol):
    """Port for running commands in an ephemeral sandbox with a change set applied."""

    def run(
        self,
        commands: Sequence[CommandSpec],
        changes: ChangeSet,
        ref: str,
        *,
        fail_fast: bool = True,
    ) -> SandboxResult:
        """Create a workspace at ref, apply changes, run commands, return results.

        With ``fail_fast`` (the default), commands after the first
        failure are not executed: their results are marked
        ``skipped`` so the result list always lines up with the
        command list.

        A command that exceeds its timeout is reported either by
        raising :class:`CommandTimeoutError` or by a
        :class:`CommandResult` with ``timed_out=True`` for that
        command (adapters that can clean up the process tree report
        the result; callers must handle both shapes).

        Raises:
            SandboxError: on sandbox infrastructure failure.
            CommandTimeoutError: if any command exceeds its timeout.
        """
        ...
