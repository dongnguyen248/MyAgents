"""SANDBOX_ERROR cause details (FIX-3 item 3): every sandbox failure
carries its phase, exception type, errno, command name, working
directory and elapsed time instead of flattening into a generic
message with empty details."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from asf.configuration.platform import RetryPolicySettings
from asf.tools.changeset import ChangeSet, FileChange
from asf.tools.changeset_apply import apply_changeset
from asf.tools.fake import ScriptedSandbox
from asf.tools.local import LocalSandbox, LocalWorkspace, WorkspaceSandbox
from asf.tools.ports import (
    CommandSpec,
    CommandTimeoutError,
    SandboxApplyError,
    SandboxError,
)
from asf.tools.sandbox_python import _which_outside_cwd, resolve_sandbox_python
from asf.tools.worktree import GitWorktreeWorkspace, WorktreeError

_CREATE = ChangeSet(changes=[FileChange(path="scratch.txt", operation="create", content="x\n")])


def test_apply_modify_missing_carries_its_cause(tmp_path: Path) -> None:
    changes = ChangeSet(
        changes=[FileChange(path="docs/decisions.md", operation="modify", content="v2\n")]
    )
    with pytest.raises(SandboxError) as caught:
        apply_changeset(tmp_path, changes, allow_relabel=False)
    error = caught.value
    assert isinstance(error, SandboxApplyError)
    assert str(error) == "apply failed: cannot modify missing file file (.md)"
    assert error.details["phase"] == "start"
    assert error.details["exceptionType"] == "SandboxApplyError"
    assert error.details["cwd"] == "file"
    assert error.details["cwdExists"] is True


def test_apply_into_a_missing_root_is_a_distinct_failure(tmp_path: Path) -> None:
    missing = tmp_path / "gone"
    with pytest.raises(SandboxError) as caught:
        apply_changeset(missing, _CREATE, allow_relabel=True)
    error = caught.value
    assert isinstance(error, SandboxApplyError)
    assert "working directory does not exist" in str(error)
    assert str(missing) not in str(error)
    assert "antivirus" in str(error)
    assert error.details["cwdExists"] is False


def test_every_apply_validation_failure_is_an_apply_error(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("base\n", encoding="utf-8")
    cases = [
        ChangeSet(changes=[FileChange(path="app.py", operation="create", content="x\n")]),
        ChangeSet(changes=[FileChange(path="ghost.py", operation="delete", content=None)]),
        ChangeSet(changes=[FileChange(path="../evil.py", operation="create", content="x\n")]),
    ]
    for changes in cases:
        with pytest.raises(SandboxApplyError):
            apply_changeset(tmp_path, changes, allow_relabel=True)


def test_apply_failed_is_not_a_configurable_retry_code() -> None:
    # SANDBOX_APPLY_FAILED is deliberately absent from the valid
    # retryOn set, so a workflow cannot opt back into retrying it.
    with pytest.raises(ValidationError, match="SANDBOX_APPLY_FAILED"):
        RetryPolicySettings(max_attempts=2, retry_on=["SANDBOX_APPLY_FAILED"])


def test_spawn_failure_carries_errno_and_the_command_name_only(
    tmp_path: Path,
) -> None:
    spec = CommandSpec(("no-such-executable-asf", "DO-NOT-LEAK"))
    with pytest.raises(SandboxError) as caught:
        LocalSandbox(tmp_path).run([spec], _CREATE, "main")
    error = caught.value
    assert error.details["phase"] == "start"
    assert error.details["exceptionType"] == "FileNotFoundError"
    assert error.details["errno"] == 2
    assert error.details["commandName"] == "command"
    assert error.details["cwd"] == "file"
    assert error.details["cwdExists"] is True
    assert error.details["elapsedMs"] >= 0
    assert "DO-NOT-LEAK" not in str(error)
    assert "DO-NOT-LEAK" not in str(error.details)


def test_missing_cwd_at_spawn_is_a_distinct_failure(tmp_path: Path) -> None:
    missing = tmp_path / "gone"
    sandbox = LocalSandbox(missing)
    with pytest.raises(SandboxError) as caught:
        sandbox._run_commands([CommandSpec(("python", "-c", "pass"))])
    error = caught.value
    assert "Working directory does not exist" in str(error)
    assert "antivirus" in str(error)
    assert error.details["phase"] == "start"
    assert error.details["cwdExists"] is False
    assert error.details["commandName"] == "python"


def test_untrusted_workspace_and_change_paths_do_not_reach_errors_or_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    private = "private-workspace-identifier"
    missing = tmp_path / private
    with pytest.raises(SandboxError) as caught:
        LocalSandbox(missing)._run_commands([CommandSpec(("python", "-c", "pass"))])
    assert private not in str(caught.value)
    assert private not in str(caught.value.details)
    changes = ChangeSet(changes=[FileChange(path=f"{private}.py", operation="modify", content="x")])
    apply_changeset(tmp_path, changes, allow_relabel=True)
    assert private not in caplog.text


def test_sandbox_configuration_and_command_errors_hide_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private = "private-interpreter-identifier"
    with pytest.raises(ValueError) as configured:
        resolve_sandbox_python(str(tmp_path / private), project_id="project")
    assert private not in str(configured.value)
    monkeypatch.setattr(
        "asf.tools.sandbox_python.shutil.which", lambda *args, **kwargs: str(tmp_path)
    )
    with pytest.raises(ValueError) as executable:
        _which_outside_cwd(private, {"PATH": str(tmp_path.parent)}, tmp_path)
    assert private not in str(executable.value)
    assert str(tmp_path) not in str(executable.value)


def test_dirty_workspace_error_hides_root_and_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "private-workspace-identifier"
    target = "private-file-identifier.py"
    workspace = LocalWorkspace(worktrees=GitWorktreeWorkspace(tmp_path / "worktrees"))
    monkeypatch.setattr("asf.tools.local.is_git_repo", lambda path: True)
    monkeypatch.setattr("asf.tools.local.run_git", lambda *args: f" M {target}")
    with pytest.raises(SandboxError) as caught:
        workspace.refuse_dirty_direct_targets(root, [target])
    assert str(root) not in str(caught.value)
    assert target not in str(caught.value)


def test_timeout_error_carries_phase_and_command_name() -> None:
    error = CommandTimeoutError(CommandSpec(("pytest", "-q"), timeout_seconds=7))
    assert str(error) == "Command timed out after 7s: pytest"
    assert error.details == {
        "phase": "run",
        "exceptionType": "CommandTimeoutError",
        "commandName": "pytest",
        "elapsedMs": 7000,
    }


def test_worktree_prep_failure_is_a_select_phase_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = LocalWorkspace(
        {"proj": tmp_path / "repo"},
        worktrees=GitWorktreeWorkspace(tmp_path / "worktrees"),
    )

    def fail_current_root(ref: str | None = None) -> Path | None:
        raise WorktreeError("git worktree add failed in repo: fatal: invalid reference")

    monkeypatch.setattr(workspace, "current_root", fail_current_root)
    sandbox = WorkspaceSandbox(workspace, ScriptedSandbox())
    with pytest.raises(SandboxError) as caught:
        sandbox.run([CommandSpec(("python", "-c", "pass"))], _CREATE, "main")
    error = caught.value
    assert "git worktree add failed" in str(error)
    assert error.details["phase"] == "select"
    assert error.details["exceptionType"] == "WorktreeError"


def test_apply_oserror_sanitizes_filename_and_os_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    secret_path = r"C:\Users\alice\secret-proj\src\x.py"

    def fail_write(self: Path, data: bytes) -> int:
        raise PermissionError(13, "[WinError 5] Access is denied", secret_path)

    monkeypatch.setattr(Path, "write_bytes", fail_write)
    changes = ChangeSet(changes=[FileChange(path="src/x.py", operation="create", content="x\n")])
    with pytest.raises(SandboxApplyError) as caught:
        apply_changeset(tmp_path, changes, allow_relabel=False)
    error = caught.value
    assert error.__cause__ is None
    assert "PermissionError" in str(error)
    assert "file (.py)" in str(error)
    assert error.details["exceptionType"] == "PermissionError"
    assert error.details["errno"] == 13
    for leak in ("alice", "secret-proj", "WinError", "Access is denied", r"C:\Users"):
        assert leak not in str(error)
        assert leak not in str(error.details)
        assert leak not in caplog.text


def test_edit_blocks_sanitizes_absolute_and_secret_paths_by_channel() -> None:
    from asf.tools.edit_blocks import EditBlockError, parse_edit_blocks

    for bad_path in (
        r"C:\Users\alice\secret-proj\src\x.py",
        "/home/alice/secret-proj/src/x.py",
    ):
        with pytest.raises(EditBlockError) as caught:
            parse_edit_blocks(f"DELETE: {bad_path}\n", existing_files={})
        for leak in ("alice", "secret-proj", r"C:\Users", "/home/alice"):
            assert leak not in str(caught.value)
            assert leak not in caught.value.safe_message

    with pytest.raises(EditBlockError) as secret_rel:
        parse_edit_blocks(
            "DELETE: sk-live-abc123.py\n",
            existing_files={},
            expected_files=["src/app.py"],
        )
    assert "sk-live-abc123.py" in str(secret_rel.value)
    assert "sk-live-abc123" not in secret_rel.value.safe_message
    assert "file (.py)" in secret_rel.value.safe_message


def test_worktree_oserror_hides_repo_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from asf.tools.worktree import _run_git_proc

    repo = tmp_path / "secret-proj"

    def fail_run(*args: object, **kwargs: object) -> object:
        raise FileNotFoundError(2, "No such file", str(repo))

    monkeypatch.setattr("asf.tools.worktree.subprocess.run", fail_run)
    with pytest.raises(WorktreeError) as caught:
        _run_git_proc(repo, ("status",))
    assert "secret-proj" not in str(caught.value)
    assert "FileNotFoundError" in str(caught.value)
