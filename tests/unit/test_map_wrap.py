from __future__ import annotations

import json
import threading
import time
import unittest
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from asf.contracts.map_events import MapEvent
from asf.contracts.models import AgentRequest
from asf.integrations.hosting.http import HttpResponse
from asf.integrations.hosting.ports import HostingError
from asf.models.map_tap import map_call_context, set_default_map_tap
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.local import LocalSandbox
from asf.tools.local_process import _notify_command
from asf.tools.map_file_trust import MapFileLabels, RunFileTrust
from asf.tools.map_label_policy import MapHostLabels, load_label_policy
from asf.tools.map_wrap import MapRepository, MapSandbox, MapTransport
from asf.tools.ports import (
    CommandObservation,
    CommandResult,
    CommandSpec,
    FileNotFoundInRepository,
    SandboxError,
    SandboxResult,
    SandboxRunOptions,
)
from tests.unit.map_delivery_helpers import wait_for_map_delivery

SECRET = "SECRET-VALUE-12345"
STARTED = datetime(2026, 11, 23, 9, 0, 0, tzinfo=UTC)


def make_request() -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        task_id="task-1",
        project_id="proj-1",
        workflow_id="software-development",
        agent_id="agent-test",
        input={},
        metadata={"runId": "run-1"},
    )


def changes() -> ChangeSet:
    return ChangeSet(changes=[FileChange(path="a.py", operation="create", content="x")])


class CollectingTap:
    def __init__(self) -> None:
        self._events: list[MapEvent] = []

    def emit(self, event: MapEvent) -> None:
        self._events.append(event)

    @property
    def events(self) -> list[MapEvent]:
        wait_for_map_delivery()
        return self._events

    def dumped(self) -> str:
        return json.dumps([event.to_contract() for event in self.events])

    def wait_for_events(self, count: int) -> None:
        deadline = time.monotonic() + 2
        while len(self.events) < count and time.monotonic() < deadline:
            time.sleep(0.01)

    def wait_for_shell(self, count: int) -> list[MapEvent]:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            events = [event for event in self.events if event.station == "shell"]
            if len(events) >= count:
                return events
            time.sleep(0.01)
        return [event for event in self.events if event.station == "shell"]


class RaisingTap:
    def emit(self, event: MapEvent) -> None:
        raise RuntimeError("tap is broken")


class FakeRepository:
    def list_tree(self, ref: str, prefix: str = "") -> tuple[str, ...]:
        return ("src/a.py",)

    def read_file(self, path: str, ref: str, max_bytes: int = 256_000) -> str:
        if path.endswith("missing.py"):
            raise FileNotFoundInRepository(path, ref)
        return "content"


class FakeSandbox:
    def __init__(self, result: SandboxResult | None = None, error: Exception | None = None) -> None:
        self._result = result
        self._error = error

    def run(
        self,
        commands: Sequence[CommandSpec],
        changes_: ChangeSet,
        ref: str,
        *,
        fail_fast: bool = True,
    ) -> SandboxResult:
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


class FakeTransport:
    def __init__(self, status: int = 200, error: Exception | None = None) -> None:
        self._status = status
        self._error = error

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> HttpResponse:
        if self._error is not None:
            raise self._error
        return HttpResponse(status=self._status, body=b"{}")


class MapWrapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tap = CollectingTap()
        set_default_map_tap(self.tap)

    def tearDown(self) -> None:
        set_default_map_tap(None)

    def test_slow_tap_does_not_delay_repository_read(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        class SlowTap:
            def emit(self, event: MapEvent) -> None:
                entered.set()
                release.wait(timeout=3)

        set_default_map_tap(SlowTap())

        def read() -> None:
            with map_call_context(make_request(), STARTED):
                MapRepository(FakeRepository()).read_file("src/example.py", "main")
            finished.set()

        worker = threading.Thread(target=read, daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(timeout=2))
            self.assertTrue(finished.wait(timeout=0.25))
        finally:
            release.set()
            worker.join(timeout=3)

    def test_repository_pulses_hide_paths_without_a_trusted_tree(self) -> None:
        repo = MapRepository(FakeRepository())
        with map_call_context(make_request(), STARTED):
            content = repo.read_file(r"E:\develops\secret-proj\src\TokenStore.cs", "main")
            tree = repo.list_tree("main", "src/asf/api")
        self.assertEqual(content, "content")
        self.assertEqual(tree, ("src/a.py",))
        labels = [event.label for event in self.tap.events]
        self.assertEqual(labels, ["file", "file", "file", "file"])
        self.assertNotIn("develops", self.tap.dumped())
        self.assertNotIn("secret-proj", self.tap.dumped())
        first = self.tap.events[0]
        self.assertEqual(first.station, "files")
        self.assertEqual(first.type, "tool")
        self.assertEqual(first.parent_id, "req-1")
        self.assertEqual(first.agent_id, "agent-test")

    def test_repository_displays_a_committed_file_after_tree_is_ready(self) -> None:
        trust = RunFileTrust()
        labels = MapFileLabels(load_label_policy({}), trust, lambda: "run-1", lambda: None)
        repo = MapRepository(FakeRepository(), labels=labels)
        with (
            patch.object(trust, "snapshot", return_value=frozenset({"src/example.py"})),
            map_call_context(make_request(), STARTED),
        ):
            repo.read_file("src/example.py", "main")
        self.assertEqual([event.label for event in self.tap.events], ["src/example.py"] * 2)

    def test_repository_error_pulses_and_propagates(self) -> None:
        repo = MapRepository(FakeRepository())
        with map_call_context(make_request(), STARTED), self.assertRaises(FileNotFoundInRepository):
            repo.read_file("src/missing.py", "main")
        end = self.tap.events[-1]
        self.assertEqual(end.status, "error")
        self.assertEqual(end.error_code, "FileNotFoundInRepository")

    def test_repository_action_is_preserved_in_both_pulses(self) -> None:
        repo = MapRepository(FakeRepository())
        with map_call_context(make_request(), STARTED):
            repo.read_file("src/example.py", "main")
            repo.list_tree("main", "src")
        self.assertEqual(
            [event.action for event in self.tap.events], ["read", "read", "list", "list"]
        )

    def test_file_changes_emit_sequential_spans_and_numeric_counts(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "edit.py").write_text("old\nkept\n", encoding="utf-8")
            (root / "remove.py").write_text("removed\n", encoding="utf-8")
            change_set = ChangeSet(
                changes=[
                    FileChange(path="create.py", operation="create", content="one\ntwo\n"),
                    FileChange(path="edit.py", operation="modify", content="new\nkept\n"),
                    FileChange(path="remove.py", operation="delete"),
                ]
            )
            with map_call_context(make_request(), STARTED):
                result = MapSandbox(LocalSandbox(root)).run_with_options(
                    [], change_set, "main", SandboxRunOptions()
                )
        self.tap.wait_for_events(9)
        self.assertEqual(result.commands, ())
        pulses = [event for event in self.tap.events if event.phase != "moment"]
        self.assertEqual(
            [event.action for event in pulses], ["create"] * 2 + ["modify"] * 2 + ["delete"] * 2
        )
        self.assertEqual([event.phase for event in pulses], ["start", "end"] * 3)
        counts = {
            event.action: (event.lines_added, event.lines_removed)
            for event in self.tap.events
            if event.metadata_update
        }
        self.assertEqual(counts, {"create": (2, 0), "modify": (1, 1), "delete": (0, 1)})
        self.assertNotIn("removed", self.tap.dumped())

    def test_file_observer_failures_do_not_change_application(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch("asf.tools.changeset_apply.ChangeObserver.start", side_effect=RuntimeError),
                patch("asf.tools.changeset_apply.ChangeObserver.end", side_effect=RuntimeError),
                map_call_context(make_request(), STARTED),
            ):
                result = MapSandbox(LocalSandbox(root)).run_with_options(
                    [], changes(), "main", SandboxRunOptions()
                )
            self.assertEqual((root / "a.py").read_text(encoding="utf-8"), "x")
        self.assertEqual(result.commands, ())

    def test_file_events_never_include_untrusted_path_or_content(self) -> None:
        change_set = ChangeSet(
            changes=[FileChange(path=f"{SECRET}.py", operation="create", content=SECRET)]
        )
        with TemporaryDirectory() as directory:
            with map_call_context(make_request(), STARTED):
                MapSandbox(LocalSandbox(Path(directory))).run_with_options(
                    [], change_set, "main", SandboxRunOptions()
                )
            self.tap.wait_for_events(3)
        self.assertEqual(len(self.tap.events), 3)
        self.assertNotIn(SECRET, self.tap.dumped())

    def test_file_apply_failure_emits_safe_error_and_preserves_exception(self) -> None:
        with TemporaryDirectory() as directory:
            sandbox = MapSandbox(LocalSandbox(Path(directory)))
            with (
                patch.object(Path, "write_bytes", side_effect=OSError(SECRET)),
                map_call_context(make_request(), STARTED),
                self.assertRaises(SandboxError) as caught,
            ):
                sandbox.run_with_options([], changes(), "main", SandboxRunOptions())
            self.assertNotIn(SECRET, str(caught.exception))
            self.tap.wait_for_events(2)
        self.assertEqual([event.phase for event in self.tap.events], ["start", "end"])
        self.assertEqual(self.tap.events[-1].error_code, "SandboxApplyError")
        self.assertNotIn(SECRET, self.tap.dumped())

    def test_file_validation_failure_emits_safe_error(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.py").write_text("original", encoding="utf-8")
            with map_call_context(make_request(), STARTED), self.assertRaises(SandboxError):
                MapSandbox(LocalSandbox(root)).run_with_options(
                    [], changes(), "main", SandboxRunOptions()
                )
            self.tap.wait_for_events(2)
            self.assertEqual((root / "a.py").read_text(encoding="utf-8"), "original")
        self.assertEqual([event.action for event in self.tap.events], ["create", "create"])
        self.assertEqual(self.tap.events[-1].status, "error")
        self.assertEqual(self.tap.events[-1].error_code, "SandboxApplyError")

    def test_scanner_failure_replaces_path_and_command_labels(self) -> None:
        result = SandboxResult(
            commands=(CommandResult(exit_code=0, stdout="", stderr="", duration_ms=1),)
        )
        repo = MapRepository(FakeRepository())
        sandbox = MapSandbox(FakeSandbox(result=result))
        with (
            patch(
                "asf.agents._shared.security.scan_secrets",
                side_effect=RuntimeError("scanner failed"),
            ),
            map_call_context(make_request(), STARTED),
        ):
            repo.read_file("src/example.py", "main")
            sandbox.run([CommandSpec(argv=("python",))], changes(), "main")
        self.assertEqual(
            [event.label for event in self.tap.events],
            ["file (.py)", "file (.py)", "command", "command"],
        )

    def test_test_commands_are_identified_without_exposing_arguments(self) -> None:
        commands = [
            CommandSpec(argv=("pytest",)),
            CommandSpec(argv=("python", "-m", "pytest")),
            CommandSpec(argv=("npm", "test")),
            CommandSpec(argv=("go", "test")),
            CommandSpec(argv=("ruff", "check")),
        ]
        result = SandboxResult(
            commands=tuple(
                CommandResult(exit_code=0, stdout="", stderr="", duration_ms=1) for _ in commands
            )
        )
        with map_call_context(make_request(), STARTED):
            MapSandbox(FakeSandbox(result=result)).run(commands, changes(), "main")
        starts = [event for event in self.tap.events if event.phase == "start"]
        self.assertEqual(
            [event.action for event in starts], ["test", "test", "test", "test", "run"]
        )
        self.assertEqual([event.command_index for event in starts], [1, 2, 3, 4, 5])
        self.assertTrue(all(event.command_total == len(commands) for event in starts))

    def test_test_classification_requires_the_runner_test_command(self) -> None:
        commands = [
            CommandSpec(argv=("npm", "run", "test")),
            CommandSpec(argv=("pnpm", "test")),
            CommandSpec(argv=("yarn", "test")),
            CommandSpec(argv=("mvn", "clean", "test")),
            CommandSpec(argv=("gradle", "test")),
            CommandSpec(argv=("vitest",)),
            CommandSpec(argv=("jest",)),
            CommandSpec(argv=("go", "build", "test")),
            CommandSpec(argv=("npm", "exec", "tool", "test")),
        ]
        result = SandboxResult(
            commands=tuple(
                CommandResult(exit_code=0, stdout="", stderr="", duration_ms=1) for _ in commands
            )
        )
        with map_call_context(make_request(), STARTED):
            MapSandbox(FakeSandbox(result=result)).run(commands, changes(), "main")
        starts = [event for event in self.tap.events if event.phase == "start"]
        self.assertEqual([event.action for event in starts], ["test"] * 7 + ["run", "run"])

    def test_options_emit_start_before_command_runs(self) -> None:
        outcome = CommandResult(exit_code=0, stdout=SECRET, stderr="", duration_ms=1)

        def execute(*args: object, **kwargs: object) -> CommandResult:
            events = self.tap.wait_for_shell(1)
            self.assertEqual([event.phase for event in events], ["start"])
            return outcome

        with TemporaryDirectory() as directory:
            sandbox = LocalSandbox(Path(directory))
            with (
                patch.object(sandbox, "_run_one", side_effect=execute),
                map_call_context(make_request(), STARTED),
            ):
                result = MapSandbox(sandbox).run_with_options(
                    [CommandSpec(argv=("pytest",))], changes(), "main", SandboxRunOptions()
                )
        self.assertEqual(result.commands, (outcome,))
        events = self.tap.wait_for_shell(2)
        self.assertEqual([event.action for event in events], ["test", "test"])
        self.assertNotIn(SECRET, self.tap.dumped())

    def test_failing_command_observer_preserves_result(self) -> None:
        def failing_observer(observation: CommandObservation) -> None:
            raise RuntimeError("observer failed")

        outcome = CommandResult(exit_code=0, stdout="", stderr="", duration_ms=1)
        with TemporaryDirectory() as directory:
            sandbox = LocalSandbox(Path(directory))
            with (
                patch.object(sandbox, "_run_one", return_value=outcome),
                map_call_context(make_request(), STARTED),
            ):
                options = SandboxRunOptions(on_command=failing_observer)
                result = MapSandbox(sandbox).run_with_options(
                    [CommandSpec(argv=("pytest",))], changes(), "main", options
                )
        self.assertEqual(result.commands, (outcome,))
        events = self.tap.wait_for_shell(2)
        self.assertEqual([event.phase for event in events], ["start", "end"])

    def test_completion_reporting_failure_preserves_result(self) -> None:
        outcome = CommandResult(exit_code=0, stdout="", stderr="", duration_ms=1)
        with TemporaryDirectory() as directory:
            sandbox = LocalSandbox(Path(directory))
            with (
                patch.object(sandbox, "_run_one", return_value=outcome),
                patch("asf.tools.map_wrap.CommandObservation", side_effect=RuntimeError),
                map_call_context(make_request(), STARTED),
            ):
                result = MapSandbox(sandbox).run_with_options(
                    [CommandSpec(argv=("pytest",))], changes(), "main", SandboxRunOptions()
                )
        self.assertEqual(result.commands, (outcome,))

    def test_completion_closes_span_when_end_notification_is_dropped(self) -> None:
        outcome = CommandResult(exit_code=3, stdout="", stderr="", duration_ms=1)

        def drop_end(options: SandboxRunOptions, observation: CommandObservation) -> None:
            if observation.phase == "start":
                _notify_command(options, observation)

        with TemporaryDirectory() as directory:
            sandbox = LocalSandbox(Path(directory))
            with (
                patch.object(sandbox, "_run_one", return_value=outcome),
                patch("asf.tools.local_process._notify_command", side_effect=drop_end),
                map_call_context(make_request(), STARTED),
            ):
                result = MapSandbox(sandbox).run_with_options(
                    [CommandSpec(argv=("pytest",))], changes(), "main", SandboxRunOptions()
                )
        events = self.tap.wait_for_shell(2)
        self.assertEqual(result.commands, (outcome,))
        self.assertEqual([event.phase for event in events], ["start", "end"])
        self.assertEqual(events[-1].error_code, "EXIT_3")

    def test_slow_original_observer_does_not_delay_map_events(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def observer(observation: CommandObservation) -> None:
            entered.set()
            release.wait(5)

        outcome = CommandResult(exit_code=0, stdout="", stderr="", duration_ms=1)
        try:
            with TemporaryDirectory() as directory:
                sandbox = LocalSandbox(Path(directory))
                with (
                    patch.object(sandbox, "_run_one", return_value=outcome),
                    map_call_context(make_request(), STARTED),
                ):
                    MapSandbox(sandbox).run_with_options(
                        [CommandSpec(argv=("pytest",))],
                        changes(),
                        "main",
                        SandboxRunOptions(on_command=observer),
                    )
                self.assertTrue(entered.wait(2))
                events = self.tap.wait_for_shell(2)
                self.assertEqual([event.phase for event in events], ["start", "end"])
        finally:
            release.set()

    def test_slow_command_observer_does_not_block_execution(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def observer(observation: CommandObservation) -> None:
            entered.set()
            release.wait(5)

        outcome = CommandResult(exit_code=0, stdout="", stderr="", duration_ms=1)
        with TemporaryDirectory() as directory:
            sandbox = LocalSandbox(Path(directory))
            options = SandboxRunOptions(on_command=observer)

            def execute() -> None:
                sandbox.run_with_options(
                    [CommandSpec(argv=("pytest",))], changes(), "main", options
                )
                finished.set()

            with patch.object(sandbox, "_run_one", return_value=outcome):
                thread = threading.Thread(target=execute)
                thread.start()
                try:
                    self.assertTrue(entered.wait(2))
                    self.assertTrue(finished.wait(1))
                finally:
                    release.set()
                    thread.join(5)

    def test_sandbox_pulses_use_command_names_never_arguments(self) -> None:
        result = SandboxResult(
            commands=(
                CommandResult(exit_code=0, stdout="", stderr="", duration_ms=120),
                CommandResult(exit_code=3, stdout="", stderr="", duration_ms=30),
                CommandResult(exit_code=-1, stdout="", stderr="", duration_ms=0, skipped=True),
            )
        )
        sandbox = MapSandbox(FakeSandbox(result=result))
        commands = [
            CommandSpec(argv=("python", "-m", "pytest", f"--api-key={SECRET}")),
            CommandSpec(argv=("npm", "test")),
            CommandSpec(argv=("dotnet", "test")),
        ]
        with map_call_context(make_request(), STARTED):
            outcome = sandbox.run(commands, changes(), "main")
        self.assertIs(outcome, result)
        starts = [e for e in self.tap.events if e.phase == "start"]
        ends = [e for e in self.tap.events if e.phase == "end"]
        self.assertEqual([e.label for e in starts], ["python", "npm", "command"])
        self.assertEqual([e.status for e in ends], ["ok", "error", "blocked"])
        self.assertEqual(ends[1].error_code, "EXIT_3")
        self.assertEqual(ends[0].duration_ms, 120)
        self.assertNotIn(SECRET, self.tap.dumped())
        self.assertNotIn("api-key", self.tap.dumped())

    def test_sandbox_pulses_are_sequential_never_parallel(self) -> None:
        result = SandboxResult(
            commands=(
                CommandResult(exit_code=0, stdout="", stderr="", duration_ms=100),
                CommandResult(exit_code=0, stdout="", stderr="", duration_ms=200),
                CommandResult(exit_code=-1, stdout="", stderr="", duration_ms=0, skipped=True),
            )
        )
        sandbox = MapSandbox(FakeSandbox(result=result))
        commands = [
            CommandSpec(argv=("python", "-m", "pytest")),
            CommandSpec(argv=("npm", "test")),
            CommandSpec(argv=("dotnet", "test")),
        ]
        with map_call_context(make_request(), STARTED):
            sandbox.run(commands, changes(), "main")
        sequence = [(e.phase, e.label) for e in self.tap.events]
        self.assertEqual(
            sequence,
            [
                ("start", "python"),
                ("end", "python"),
                ("start", "npm"),
                ("end", "npm"),
                ("start", "command"),
                ("end", "command"),
            ],
        )
        open_spans = 0
        for event in self.tap.events:
            open_spans += 1 if event.phase == "start" else -1
            self.assertLessEqual(open_spans, 1)
        starts = self.tap.events[0::2]
        ends = self.tap.events[1::2]
        self.assertEqual((ends[0].ts - starts[0].ts).total_seconds(), 0.1)
        self.assertEqual(starts[1].ts, ends[0].ts)
        self.assertEqual((ends[1].ts - starts[1].ts).total_seconds(), 0.2)
        self.assertEqual(ends[2].status, "blocked")

    def test_sandbox_exception_ends_first_command_as_error(self) -> None:
        sandbox = MapSandbox(FakeSandbox(error=SandboxError("spawn failed")))
        commands = [CommandSpec(argv=("python", "-m", "pytest")), CommandSpec(argv=("npm", "test"))]
        with map_call_context(make_request(), STARTED), self.assertRaises(SandboxError):
            sandbox.run(commands, changes(), "main")
        ends = [e for e in self.tap.events if e.phase == "end"]
        self.assertEqual([e.status for e in ends], ["error", "blocked"])
        self.assertEqual(ends[0].error_code, "SandboxError")

    def test_transport_pulses_use_host_only(self) -> None:
        labels = MapHostLabels(load_label_policy({}), lambda: frozenset({"gitlab.local"}))
        transport = MapTransport(FakeTransport(), labels=labels)
        url = f"https://alice-wonderland:rabbit-hole-9@gitlab.local:8443/api/v4/x?token={SECRET}"
        with map_call_context(make_request(), STARTED):
            response = transport("GET", url, {"Authorization": f"Bearer {SECRET}"}, None)
        self.assertEqual(response.status, 200)
        self.assertEqual([e.label for e in self.tap.events], ["gitlab.local", "gitlab.local"])
        dumped = self.tap.dumped()
        for leaked in (SECRET, "alice-wonderland", "rabbit-hole-9", "token=", "Bearer"):
            self.assertNotIn(leaked, dumped)

    def test_transport_hides_untrusted_hosts(self) -> None:
        labels = MapHostLabels(load_label_policy({}), lambda: frozenset({"gitlab.local"}))
        transport = MapTransport(FakeTransport(), labels=labels)
        with map_call_context(make_request(), STARTED):
            transport("GET", "https://private-name.example/path", {}, None)
        self.assertEqual([event.label for event in self.tap.events], ["host", "host"])

    def test_transport_http_error_and_exception(self) -> None:
        transport = MapTransport(FakeTransport(status=502))
        with map_call_context(make_request(), STARTED):
            transport("POST", "https://api.github.com/x", {}, b"{}")
        self.assertEqual(self.tap.events[-1].error_code, "HTTP_502")
        failing = MapTransport(FakeTransport(error=HostingError("down", retryable=True)))
        with map_call_context(make_request(), STARTED), self.assertRaises(HostingError):
            failing("GET", "https://api.github.com/x", {}, None)
        self.assertEqual(self.tap.events[-1].error_code, "HostingError")

    def test_bound_run_attributes_without_an_agent_context(self) -> None:
        repo = MapRepository(
            FakeRepository(), bound_run=lambda: "run-9", bound_project=lambda: "proj-9"
        )
        repo.list_tree("main")
        self.assertEqual(len(self.tap.events), 2)
        self.assertEqual(self.tap.events[0].run_id, "run-9")
        self.assertEqual(self.tap.events[0].project_id, "proj-9")
        self.assertTrue(self.tap.events[0].span_id.startswith("run:run-9:tool:"))

    def test_no_context_and_no_binding_stays_silent(self) -> None:
        repo = MapRepository(FakeRepository())
        self.assertEqual(repo.read_file("src/a.py", "main"), "content")
        self.assertEqual(self.tap.events, [])

    def test_raising_tap_never_changes_results(self) -> None:
        set_default_map_tap(RaisingTap())
        repo = MapRepository(FakeRepository())
        transport = MapTransport(FakeTransport())
        with map_call_context(make_request(), STARTED):
            self.assertEqual(repo.read_file("src/a.py", "main"), "content")
            self.assertEqual(transport("GET", "https://api.github.com/x", {}, None).status, 200)

    def test_read_base_file_and_provenance_forwarding(self) -> None:
        import subprocess
        import tempfile
        from pathlib import Path

        from asf.tools.local import LocalRepository
        from asf.tools.ports import FileNotFoundInRepository

        fallback_repo = MapRepository(FakeRepository())
        self.assertEqual(fallback_repo.read_base_file("src/a.py", "main"), "content")
        self.assertIsNone(fallback_repo.base_snapshot_provenance("main"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            subprocess.run(
                ["git", "config", "user.email", "t@example.com"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Test"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            (root / "tracked.py").write_text("v = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "tracked.py"], cwd=root, check=True, capture_output=True)
            subprocess.run(
                ["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True
            )
            (root / "utils.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

            wrapped = MapRepository(LocalRepository(root))
            self.assertEqual(wrapped.read_base_file("tracked.py", "HEAD"), "v = 1\n")
            with self.assertRaises(FileNotFoundInRepository):
                wrapped.read_base_file("utils.py", "HEAD")
            self.assertIsNotNone(wrapped.base_snapshot_provenance("HEAD"))

    def test_fix_agent_with_wrapped_git_worktree_untracked_create(self) -> None:
        import subprocess
        import tempfile
        from pathlib import Path

        from asf.tools.local import LocalRepository
        from tests.unit.test_fix_agent import fix_agent_blocks, fix_request_with

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            subprocess.run(
                ["git", "config", "user.email", "t@example.com"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Test"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            (root / "tracked.py").write_text("v = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "tracked.py"], cwd=root, check=True, capture_output=True)
            subprocess.run(
                ["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True
            )
            (root / "utils.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

            wrapped = MapRepository(LocalRepository(root))
            fix_reply = (
                "````text\n"
                "FILE: utils.py\n"
                "<<<<<<< SEARCH\n"
                "    return a + b\n"
                "=======\n"
                "    return a + b + 0\n"
                ">>>>>>> REPLACE\n"
                "````\n"
            )
            agent, _gw = fix_agent_blocks([fix_reply], repair_attempts=1, repository=wrapped)
            req = fix_request_with(
                [
                    {
                        "path": "utils.py",
                        "operation": "create",
                        "content": "def add(a, b):\n    return a + b\n",
                    }
                ],
                ["utils.py"],
            )
            result = agent.execute(req)
            self.assertEqual(result.status, "SUCCESS")
            changes = result.artifacts[0].content["changeSet"]["changes"]
            self.assertEqual(changes[0]["operation"], "create")


if __name__ == "__main__":
    unittest.main()
