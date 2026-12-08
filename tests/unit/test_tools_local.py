"""Local filesystem repository/sandbox adapters (tools.local)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.fake import InMemoryRepository, ScriptedSandbox
from asf.tools.local import (
    LocalRepository,
    LocalSandbox,
    LocalWorkspace,
    WorkspaceRepository,
    WorkspaceSandbox,
)
from asf.tools.ports import (
    CommandResult,
    CommandSpec,
    FileNotFoundInRepository,
    FileTooLargeError,
    RepositoryError,
    SandboxError,
)


def _write(root: Path, relative: str, content: str) -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content.encode("utf-8"))


def _changeset(*changes: FileChange) -> ChangeSet:
    return ChangeSet(changes=list(changes))


PYTHON = sys.executable


def test_local_repository_reads_and_lists(tmp_path: Path):
    _write(tmp_path, "src/app.py", "print('hi')\n")
    _write(tmp_path, "README.md", "# demo\n")
    _write(tmp_path, ".git/config", "ignored")
    repository = LocalRepository(tmp_path)
    assert repository.read_file("src/app.py", "main") == "print('hi')\n"
    assert repository.list_tree("main") == ("README.md", "src/app.py")
    assert repository.list_tree("main", prefix="src/") == ("src/app.py",)


def test_local_repository_errors(tmp_path: Path):
    repository = LocalRepository(tmp_path)
    with pytest.raises(FileNotFoundInRepository):
        repository.read_file("missing.py", "main")
    _write(tmp_path, "big.txt", "x" * 100)
    with pytest.raises(FileTooLargeError):
        repository.read_file("big.txt", "main", max_bytes=10)
    for bad in ("../outside.txt", "/abs/path.txt", "..\\win.txt"):
        with pytest.raises(RepositoryError):
            repository.read_file(bad, "main")


def test_local_sandbox_applies_changeset_and_runs_commands(tmp_path: Path):
    _write(tmp_path, "keep.py", "VALUE = 1\n")
    sandbox = LocalSandbox(tmp_path)
    changes = _changeset(
        FileChange(path="pkg/mod.py", operation="create", content="VALUE = 42\n"),
        FileChange(path="keep.py", operation="modify", content="VALUE = 2\n"),
    )
    result = sandbox.run(
        [CommandSpec(argv=(PYTHON, "-c", "import pkg.mod; print(pkg.mod.VALUE)"))],
        changes,
        "main",
    )
    assert (tmp_path / "pkg" / "mod.py").read_text(encoding="utf-8") == "VALUE = 42\n"
    assert (tmp_path / "keep.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    assert result.commands[0].exit_code == 0
    assert result.commands[0].stdout.strip() == "42"


def test_local_sandbox_reports_real_failures_and_deletes(tmp_path: Path):
    _write(tmp_path, "gone.py", "x = 1\n")
    sandbox = LocalSandbox(tmp_path)
    result = sandbox.run(
        [CommandSpec(argv=(PYTHON, "-c", "raise SystemExit(3)"))],
        _changeset(FileChange(path="gone.py", operation="delete")),
        "main",
    )
    assert not (tmp_path / "gone.py").exists()
    assert result.commands[0].exit_code == 3


def test_local_sandbox_validates_before_touching_the_tree(tmp_path: Path):
    _write(tmp_path, "a.py", "a = 1\n")
    sandbox = LocalSandbox(tmp_path)
    with pytest.raises(SandboxError):
        sandbox.run(
            [],
            _changeset(
                FileChange(path="b.py", operation="create", content="b = 1\n"),
                FileChange(path="a.py", operation="create", content="dup\n"),
            ),
            "main",
        )
    assert not (tmp_path / "b.py").exists()  # nothing was applied
    with pytest.raises(SandboxError):
        sandbox.run(
            [],
            _changeset(FileChange(path="../evil.py", operation="create", content="x")),
            "main",
        )


def test_local_sandbox_timeout_and_missing_executable(tmp_path: Path):
    sandbox = LocalSandbox(tmp_path)
    changes = _changeset(FileChange(path="a.py", operation="create", content="a = 1\n"))
    # A timeout is reported as a result (timed_out=True, the process
    # tree already killed), not raised: callers such as the test
    # agent branch on the flag. (Previously this raised
    # CommandTimeoutError; the port contract now allows either
    # shape and this adapter returns the result.)
    result = sandbox.run(
        [
            CommandSpec(
                argv=(PYTHON, "-c", "import time; time.sleep(30)"),
                timeout_seconds=1,
            )
        ],
        changes,
        "main",
    )
    assert result.commands[0].timed_out is True
    assert result.commands[0].exit_code != 0
    with pytest.raises(SandboxError):
        sandbox.run(
            [CommandSpec(argv=("definitely-not-a-real-executable-xyz",))],
            changes,
            "main",
        )


def test_workspace_routing_falls_back_without_a_root(tmp_path: Path):
    _write(tmp_path, "real.py", "REAL\n")
    workspace = LocalWorkspace({"local-proj": tmp_path})
    repository = WorkspaceRepository(workspace, InMemoryRepository())
    sandbox = WorkspaceSandbox(
        workspace,
        ScriptedSandbox(
            default_result=CommandResult(
                exit_code=0,
                stdout="fake",
                stderr="",
                duration_ms=1,
            )
        ),
    )
    changes = _changeset(FileChange(path="new.py", operation="create", content="n\n"))

    # Unbound / unknown project: the fallbacks answer, the folder is untouched.
    workspace.bind("other-proj")
    with pytest.raises(FileNotFoundInRepository):
        repository.read_file("real.py", "main")
    assert sandbox.run([], changes, "main").commands == ()

    # Bound to the local project: real folder reads and writes.
    workspace.bind("local-proj")
    assert repository.read_file("real.py", "main") == "REAL\n"
    result = sandbox.run(
        [CommandSpec(argv=(PYTHON, "-c", "print(open('new.py').read().strip())"))],
        changes,
        "main",
    )
    assert result.commands[0].stdout.strip() == "n"
    assert (tmp_path / "new.py").exists()

    workspace.remove("local-proj")
    assert workspace.current_root() is None


def test_sandbox_prepends_worktree_src_to_pythonpath(tmp_path: Path):
    _write(tmp_path, "src/asf/__init__.py", "__marker__ = 'worktree'\n")
    sandbox = LocalSandbox(tmp_path)
    result = sandbox.run(
        [CommandSpec(argv=(PYTHON, "-c", "import asf; print(asf.__file__)"))],
        _changeset(FileChange(path="tmp.txt", operation="create", content="ok\n")),
        "main",
    )
    assert result.commands[0].exit_code == 0
    imported = Path(result.commands[0].stdout.strip()).resolve()
    assert imported == (tmp_path / "src" / "asf" / "__init__.py").resolve()


def _create_symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"Symlinks unavailable on this host: {exc}")


def test_local_repository_blocks_denied_paths_and_lists_only_allowed(tmp_path: Path):
    _write(tmp_path, "src/app.py", "print('ok')\n")
    _write(tmp_path, ".env", "API_KEY=secret\n")
    _write(tmp_path, "config/.env.local", "DB_PASS=secret\n")
    _write(tmp_path, "certs/server.key", "PRIVATE\n")
    _write(tmp_path, "certs/ca.pem", "CERT\n")
    repo = LocalRepository(tmp_path)

    tree = repo.list_tree("HEAD")
    assert tree == ("src/app.py",)
    assert repo.read_file("src/app.py", "HEAD") == "print('ok')\n"

    for blocked in (".env", "config/.env.local", "certs/server.key", "certs/ca.pem"):
        with pytest.raises(RepositoryError, match="Access denied"):
            repo.read_file(blocked, "HEAD")


def test_local_repository_blocks_symlinks_outside_and_to_denied_files(tmp_path: Path):
    root = tmp_path / "proj"
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE\n", encoding="utf-8")
    _write(root, "src/ok.py", "x = 1\n")
    _write(root, ".env", "SECRET=1\n")
    _create_symlink_or_skip(root / "escape.txt", outside)
    _create_symlink_or_skip(root / "leak.txt", root / ".env")
    repo = LocalRepository(root)

    assert repo.read_file("src/ok.py", "HEAD") == "x = 1\n"
    with pytest.raises(RepositoryError):
        repo.read_file("escape.txt", "HEAD")
    with pytest.raises(RepositoryError):
        repo.read_file("leak.txt", "HEAD")


def test_implement_agent_rejects_expected_files_pointing_to_denied_or_symlink(tmp_path: Path):
    from datetime import UTC, datetime

    from asf.agents.base import AgentRuntime
    from asf.agents.implement.agent import ImplementAgent, ImplementSettings
    from asf.agents.implement.prompts import ImplementPrompts
    from asf.contracts.models import AgentRequest, Artifact
    from asf.models.fake import ScriptedModelGateway

    _write(tmp_path, ".env", "SECRET=1\n")
    _create_symlink_or_skip(tmp_path / "alias.py", tmp_path / ".env")
    now = datetime(2026, 1, 1, tzinfo=UTC)
    prompts = ImplementPrompts(system="impl", contract="contract")
    agent = ImplementAgent(
        AgentRuntime(ScriptedModelGateway(["unused"]), lambda: now, lambda: "id-1"),
        LocalRepository(tmp_path),
        ImplementSettings(prompts=prompts),
    )

    def _req(expected: list[str]) -> AgentRequest:
        spec = Artifact(
            id="s1",
            type="SPEC",
            name="SPEC.md",
            version="1",
            content={"format": "markdown", "text": "## Goal\nHi\n"},
            created_by="agent-spec",
            created_at=now,
        )
        plan = Artifact(
            id="p1",
            type="PLAN",
            name="PLAN.md",
            version="1",
            content={"format": "markdown", "text": "## Plan\nHi\n"},
            created_by="agent-plan",
            created_at=now,
            metadata={"specArtifactId": "s1", "specVersion": "1"},
        )
        task = Artifact(
            id="t1",
            type="TASK",
            name="TASK.json",
            version="1",
            content={
                "format": "json",
                "text": "Tasks",
                "tasks": [
                    {"id": "T1", "title": "T", "description": "D", "expectedFiles": expected}
                ],
            },
            created_by="agent-task",
            created_at=now,
            metadata={
                "specArtifactId": "s1",
                "specVersion": "1",
                "planArtifactId": "p1",
                "planVersion": "1",
            },
        )
        return AgentRequest(
            request_id="req-1",
            workflow_id="wf",
            task_id="T1",
            project_id="p1",
            agent_id="agent-implement",
            artifacts=[spec, plan, task],
            input={"taskItemId": "T1", "ref": "HEAD"},
        )

    res_env = agent.execute(_req([".env"]))
    assert res_env.status == "REJECTED"
    assert res_env.errors and "Access denied" in res_env.errors[0].message

    res_link = agent.execute(_req(["alias.py"]))
    assert res_link.status == "REJECTED"
    assert res_link.errors and "Access denied" in res_link.errors[0].message
