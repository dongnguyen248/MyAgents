"""Per-run git worktrees for local projects.

Writing change sets straight into the user's working tree (the old
Local Workspace behaviour) leaves a failed or cancelled run's
half-applied code behind, and two runs of one project trample each
other. When a project's folder is a git repository, each run instead
works in its OWN worktree:

    <worktrees_root>/<project_id>/<run_id>/   on branch asf/<run_id>

created from the step's ref (default HEAD). State convention:

- The test sandbox resets a dirty worktree to HEAD before applying a
  new change set, so a fix's replacement CODE lands on the last
  committed (passing) state, never layered over the broken attempt.
- When a test step reports PASS, the worktree is committed (message
  names the task item and the CODE artifact id/version), so the next
  item — and the fix loop's baseline — build on green state.
- When a run ends FAILED or CANCELLED its worktree and branch are
  removed (configurable); a COMPLETED run's worktree is kept so the
  user can review and merge branch ``asf/<run_id>`` themselves.
- At startup, :meth:`GitWorktreeWorkspace.sweep` removes orphaned
  worktrees: directories whose run is unknown to the run store or
  ended FAILED/CANCELLED.

Projects whose folder is NOT a git repository keep the old direct
behaviour — the workspace logs a loud warning (see
``asf.tools.local``) because their runs have no isolation or
rollback.

Git is only ever invoked as an argv list (never through a shell),
paths are absolute and root-checked, and run ids / branch names are
validated against a conservative pattern before they reach a command
line or a path.
"""

from __future__ import annotations

import contextlib
import logging
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from asf.agents._shared.security import redact_text
from asf.tools.ports import SandboxError, safe_path_label
from asf.tools.worktree_retention import worktree_branch_name

__all__ = ["GitWorktreeWorkspace", "WorktreeError", "validate_run_id"]

logger = logging.getLogger(__name__)

_MAX_REASON_CHARS = 200


@dataclass(frozen=True)
class _WorktreeTarget:
    project_root: Path
    path: Path
    branch: str
    ref: str
    existing: bool


#: Run ids become branch names (``asf/<run_id>``) and directory
#: names: start alphanumeric, then alphanumerics, dash, underscore.
#: This is a subset of what git accepts as a ref component, so a
#: validated id is always a safe branch suffix and a safe path part.
_RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_PROJECT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_GIT_TIMEOUT_SECONDS = 180
_COMMITTER = ("-c", "user.name=AI Software Agents", "-c", "user.email=asf@localhost")


def start_committed_tree_read(root: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        ["git", "-C", str(root), "ls-tree", "-r", "-z", "--name-only", "HEAD"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )


class WorktreeError(SandboxError):
    """A git worktree operation failed."""

    def __init__(
        self,
        message: str,
        *,
        operation: str | None = None,
        reason: str | None = None,
        ref: str | None = None,
    ) -> None:
        super().__init__(message)
        self.operation = operation
        self.reason = reason
        self.ref = ref


def _sanitize_git_detail(detail: str, *paths: Path) -> str:
    sanitized = detail
    for path in paths:
        for variant in (str(path), str(path.resolve()), path.as_posix()):
            if variant:
                sanitized = sanitized.replace(variant, "<path>")
    return redact_text(sanitized).strip()[:_MAX_REASON_CHARS]


def _classify_worktree_failure(detail: str, ref: str, *paths: Path) -> str:
    lower = detail.lower()
    if "already used by worktree" in lower:
        return "Worktree branch is already checked out in another worktree"
    if "missing but already registered" in lower or "'prune' or 'remove' to clear" in lower:
        return "Stale worktree registration exists in repository metadata"
    if "already exists" in lower:
        return "Worktree target directory already exists"
    if "invalid reference" in lower or "not a valid object name" in lower:
        return f"Git ref '{ref}' does not exist in repository"
    return _sanitize_git_detail(detail, *paths) or "Git worktree operation failed"


def validate_run_id(run_id: str) -> str:
    if not _RUN_ID_PATTERN.match(run_id or ""):
        raise ValueError(
            f"Run id {run_id!r} is not safe for a worktree branch/path",
        )
    return run_id


def _validate_project_id(project_id: str) -> str:
    if not _PROJECT_ID_PATTERN.match(project_id or "") or project_id in {".", ".."}:
        raise ValueError(f"Project id {project_id!r} is not a safe path part")
    return project_id


def _validate_ref(ref: str) -> str:
    """A committish passed as one argv element: no option injection."""
    if not ref or ref.startswith("-") or any(ch.isspace() for ch in ref):
        raise ValueError(f"Unsafe git ref {ref!r}")
    return ref


def _log_worktree_failure(project_id: str, run_id: str, ref: str, exc: WorktreeError) -> None:
    logger.warning(
        "Worktree setup failed (project=%s run=%s operation=%s ref=%s reason=%s)",
        project_id,
        run_id,
        exc.operation or "worktree",
        exc.ref or ref,
        exc.reason or "worktree operation failed",
    )


def _run_git_proc(repo: Path, args: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    op = args[0] if args else "git"
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except OSError as error:
        label = safe_path_label(str(repo))
        raise WorktreeError(
            f"Could not run git in {label}: {type(error).__name__} (errno={error.errno})",
            operation=op,
            reason=_sanitize_git_detail(str(error), repo),
        ) from None
    except subprocess.TimeoutExpired:
        label = safe_path_label(str(repo))
        raise WorktreeError(
            f"git {' '.join(args[:2])} timed out in {label}",
            operation=op,
            reason=f"Git {op} timed out",
        ) from None


def run_git(repo: Path, *args: str) -> str:
    """Runs git in ``repo`` (argv list, no shell) and returns stdout."""
    op = args[0] if args else "git"
    proc = _run_git_proc(repo, args)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        last = detail[-1] if detail else "unknown error"
        raise WorktreeError(
            f"git {' '.join(args)} failed in {repo}: {last}",
            operation=op,
            reason=_sanitize_git_detail(last, repo),
        )
    return proc.stdout


_GIT_REPO_CACHE: dict[Path, bool] = {}


def is_git_repo(path: Path) -> bool:
    """Return True if ``path`` is inside a Git work tree (cached)."""
    cached = _GIT_REPO_CACHE.get(path)
    if cached is None:
        try:
            run_git(path, "rev-parse", "--git-dir")
            cached = True
        except WorktreeError:
            cached = False
        _GIT_REPO_CACHE[path] = cached
    return cached


class GitWorktreeWorkspace:
    """Owns the worktree directories of every local git project."""

    def __init__(
        self,
        worktrees_root: Path,
        *,
        cleanup_completed: bool = False,
    ) -> None:
        self._root = Path(worktrees_root)
        self._run_branches: dict[str, str] = {}
        self._allow_existing_branches: set[str] = set()
        self._cleanup_completed = cleanup_completed
        self._ensure_lock = threading.Lock()

    @property
    def root(self) -> Path:
        return self._root

    def worktree_path(self, project_id: str, run_id: str) -> Path:
        _validate_project_id(project_id)
        validate_run_id(run_id)
        path = (self._root / project_id / run_id).resolve()
        if not path.is_relative_to(self._root.resolve()):
            raise ValueError("Worktree path escapes the worktrees root")
        return path

    def has_worktree(self, project_id: str, run_id: str) -> bool:
        try:
            return (self.worktree_path(project_id, run_id) / ".git").exists()
        except ValueError:
            return False

    # -- lifecycle --------------------------------------------------------

    def _ensure_unlocked(self, target: _WorktreeTarget, project_id: str, run_id: str) -> None:
        target.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            existing = run_git(target.project_root, "branch", "--list", target.branch).strip()
            if existing and run_id not in self._allow_existing_branches:
                raise WorktreeError(
                    f"Working branch {target.branch!r} already exists",
                    operation="create_worktree",
                    reason="Working branch already exists",
                    ref=target.ref,
                )
            if not existing:
                self._verify_ref(target.project_root, target.ref)
            self._create_worktree(
                _WorktreeTarget(
                    target.project_root,
                    target.path,
                    target.branch,
                    target.ref,
                    existing=bool(existing),
                )
            )
            self._allow_existing_branches.add(run_id)
        except WorktreeError as exc:
            _log_worktree_failure(project_id, run_id, target.ref, exc)
            raise

    def ensure(
        self,
        project_root: Path,
        project_id: str,
        run_id: str,
        ref: str,
    ) -> Path:
        """Creates the run's worktree if needed and returns its path."""
        path = self.worktree_path(project_id, run_id)
        if (path / ".git").exists():
            return path
        ref = _validate_ref(ref or "HEAD")
        branch = self._run_branches.get(run_id, f"asf/{run_id}")
        with self._ensure_lock:
            if (path / ".git").exists():
                return path
            self._ensure_unlocked(
                _WorktreeTarget(project_root, path, branch, ref, existing=False),
                project_id,
                run_id,
            )
            logger.info(
                "Created worktree for run %s of project %s at %s (branch %s)",
                run_id,
                project_id,
                path,
                branch,
            )
            return path

    def register_run_branch(
        self, run_id: str, branch: str, *, allow_existing: bool = False
    ) -> None:
        self._run_branches[run_id] = branch
        if allow_existing:
            self._allow_existing_branches.add(run_id)

    def _verify_ref(self, project_root: Path, ref: str) -> None:
        try:
            run_git(project_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        except WorktreeError:
            raise WorktreeError(
                f"Target git ref {ref!r} does not exist in repository",
                operation="resolve_ref",
                reason=f"Git ref '{ref}' does not exist in repository",
                ref=ref,
            ) from None

    def _create_worktree(self, target: _WorktreeTarget) -> None:
        args = (
            ("worktree", "add", str(target.path), target.branch)
            if target.existing
            else ("worktree", "add", "-b", target.branch, str(target.path), target.ref)
        )
        try:
            run_git(target.project_root, *args)
        except WorktreeError as exc:
            reason = _classify_worktree_failure(
                str(exc), target.ref, target.project_root, target.path
            )
            raise WorktreeError(
                f"Failed to create worktree ({reason})",
                operation="create_worktree",
                reason=reason,
                ref=target.ref,
            ) from None

    def reset_if_dirty(self, worktree: Path) -> bool:
        """Resets a worktree to HEAD when it holds uncommitted changes.

        Untracked files are cleaned too: change-set "create" semantics
        need the previously applied (unpassed) files gone. Only ASF
        worktrees are ever reset — everything untracked in them was
        put there by ASF steps or the test commands they ran.
        """
        if not run_git(worktree, "status", "--porcelain").strip():
            return False
        run_git(worktree, "reset", "--hard", "HEAD")
        run_git(worktree, "clean", "-fd")
        return True

    def commit_all(self, worktree: Path, message: str) -> str | None:
        """Commits every worktree change; returns the new HEAD or None."""
        run_git(worktree, "add", "-A")
        if not run_git(worktree, "status", "--porcelain").strip():
            return None
        run_git(worktree, *_COMMITTER, "commit", "-m", message)
        return run_git(worktree, "rev-parse", "HEAD").strip()

    def remove(self, project_root: Path, project_id: str, run_id: str) -> bool:
        """Removes the run's worktree and its branch. Idempotent."""
        path = self.worktree_path(project_id, run_id)
        branch = worktree_branch_name(path, run_id)
        removed = False
        if path.exists():
            try:
                run_git(project_root, "worktree", "remove", "--force", str(path))
            except WorktreeError:
                shutil.rmtree(path, ignore_errors=True)
                with contextlib.suppress(WorktreeError):
                    run_git(project_root, "worktree", "prune")
            removed = True
        if run_git(project_root, "branch", "--list", branch).strip():
            run_git(project_root, "branch", "-D", branch)
            removed = True
        return removed

    def finish(
        self,
        project_root: Path,
        project_id: str,
        run_id: str,
        stage: str,
    ) -> str:
        """Applies the end-of-run cleanup policy; returns the action."""
        if stage in {"FAILED", "CANCELLED"}:
            self.remove(project_root, project_id, run_id)
            return "removed"
        if stage == "COMPLETED" and self._cleanup_completed:
            self.remove(project_root, project_id, run_id)
            return "removed"
        return "kept"

    def sweep(
        self,
        projects: Mapping[str, Path],
        stage_of: Callable[[str], str | None],
    ) -> list[str]:
        """Removes orphaned worktrees across the given git projects.

        ``stage_of(run_id)`` returns the run's terminal stage
        (COMPLETED / FAILED / CANCELLED), ``"ACTIVE"`` for a live run,
        or None when the run store does not know the run. Orphans are
        unknown runs and runs that ended FAILED/CANCELLED (same policy
        as :meth:`finish`). Returns a description per removal.
        """
        removed: list[str] = []
        for project_id, project_root in projects.items():
            base = self._root / project_id
            if not base.is_dir() or not is_git_repo(project_root):
                continue
            with contextlib.suppress(WorktreeError):
                run_git(project_root, "worktree", "prune")
            for child in sorted(base.iterdir()):
                if not child.is_dir() or not _RUN_ID_PATTERN.match(child.name):
                    continue
                stage = stage_of(child.name)
                if stage == "COMPLETED" and not self._cleanup_completed:
                    continue
                if stage == "ACTIVE":
                    continue
                if self.remove(project_root, project_id, child.name):
                    removed.append(
                        f"{project_id}/{child.name} "
                        f"({'unknown run' if stage is None else stage.lower()})",
                    )
        if removed:
            logger.info(
                "Startup sweep removed %d orphaned worktree(s): %s",
                len(removed),
                ", ".join(removed),
            )
        return removed
