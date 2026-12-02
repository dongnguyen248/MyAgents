"""Local Git branch discovery and safe target-branch integration."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asf.agents._shared.security import redact_text
from asf.common.constants.errors import (
    ERR_CI_FAILED,
    ERR_DIRTY_WORKTREE,
    ERR_MERGE_CONFLICT,
    ERR_PROTECTED_BRANCH,
    ERR_PUSH_TARGET_FAILED,
    ERR_PUSH_WORKING_BRANCH_FAILED,
    ERR_REMOTE_DIVERGED,
    ERR_TARGET_NOT_CHECKED_OUT,
)
from asf.tools.worktree import WorktreeError, run_git

_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


@dataclass(frozen=True)
class ProjectBranchSummary:
    """Local Git branch listing and active branch for a project."""

    project_id: str
    is_git_repo: bool
    branches: tuple[str, ...]
    current_branch: str | None

    def to_contract(self) -> dict[str, Any]:
        return {
            "projectId": self.project_id,
            "isGitRepo": self.is_git_repo,
            "branches": list(self.branches),
            "currentBranch": self.current_branch,
        }


def is_safe_branch_name(branch: str) -> bool:
    """True when ``branch`` is a safe single-arg Git branch name."""
    if not branch or branch.startswith("-") or ".." in branch:
        return False
    if any(ch.isspace() or ord(ch) < 32 for ch in branch):
        return False
    return "\\" not in branch and not branch.endswith(".lock")


def is_git_directory(repo_path: Path | None) -> bool:
    """True when ``repo_path`` exists and is a valid Git repository."""
    if repo_path is None or not repo_path.is_dir():
        return False
    try:
        run_git(repo_path, "rev-parse", "--git-dir")
    except WorktreeError:
        return False
    return True


def list_project_branches(project_id: str, repo_path: Path | None) -> dict[str, Any]:
    """List local branches (refs/heads/*) and active branch without guessing main."""
    if repo_path is None or not is_git_directory(repo_path):
        return ProjectBranchSummary(project_id, False, (), None).to_contract()
    raw = run_git(repo_path, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    branches = tuple(sorted({line.strip() for line in raw.splitlines() if line.strip()}))
    current: str | None = None
    try:
        sym = run_git(repo_path, "symbolic-ref", "--short", "-q", "HEAD").strip()
        current = sym if sym in branches else (sym or None)
    except WorktreeError:
        current = None
    return ProjectBranchSummary(project_id, True, branches, current).to_contract()


def verify_local_branch_exists(repo_path: Path | None, branch: str) -> None:
    """Fail closed if ``branch`` is unsafe or missing from a Git project's refs/heads."""
    if not is_safe_branch_name(branch):
        raise ValueError(f"Unsafe branch name: {branch!r}")
    if repo_path is None or not is_git_directory(repo_path):
        return
    try:
        run_git(repo_path, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    except WorktreeError:
        raise ValueError(f"Branch '{branch}' does not exist in project repository") from None


class BranchIntegrationError(RuntimeError):
    """Structured failure during push, sync, merge, or target push."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        local_merged: bool = False,
        pushed_commit_sha: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.local_merged = local_merged
        self.pushed_commit_sha = pushed_commit_sha


@dataclass(frozen=True)
class MergePushRequest:
    """Inputs required to merge a CI-verified commit and push targetBranch."""

    repo_path: Path
    worktree_path: Path
    working_branch: str
    target_branch: str
    verified_commit_sha: str
    expected_target_sha: str | None = None
    require_target_checked_out: bool = False


def _thread_lock_for(key: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


def _acquire_file_lock(lock_file: Path, timeout_seconds: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise BranchIntegrationError(
                    ERR_PUSH_TARGET_FAILED,
                    "Timed out waiting for repository integration lock",
                ) from None
            time.sleep(0.05)


@contextmanager
def target_branch_lock(repo_path: Path, target_branch: str | None = None) -> Iterator[None]:
    """Serialize merge/push across threads and processes sharing ``repo_path``."""
    del target_branch
    key = str(repo_path.resolve())
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    git_dir = Path(run_git(repo_path, "rev-parse", "--git-dir").strip())
    if not git_dir.is_absolute():
        git_dir = (repo_path / git_dir).resolve()
    lock_file = git_dir / f"asf-merge-{digest}.lock"
    with _thread_lock_for(key):
        _acquire_file_lock(lock_file)
        try:
            yield
        finally:
            lock_file.unlink(missing_ok=True)


def _abort_merge(path: Path) -> None:
    try:
        run_git(path, "merge", "--abort")
    except WorktreeError:
        return


def _remote_ref_sha(path: Path, ref: str) -> str:
    out = run_git(path, "ls-remote", "origin", ref).strip()
    return out.split()[0] if out else ""


def _verify_pushed_sha(
    path: Path,
    ref: str,
    expected_sha: str,
    *,
    local_merged: bool = False,
) -> None:
    code = ERR_PUSH_TARGET_FAILED if local_merged else ERR_PUSH_WORKING_BRANCH_FAILED
    pushed_sha = expected_sha if local_merged else None
    try:
        remote_sha = _remote_ref_sha(path, ref)
    except WorktreeError as exc:
        raise BranchIntegrationError(
            code,
            f"Failed to verify remote {ref} SHA: {redact_text(str(exc))}",
            local_merged=local_merged,
            pushed_commit_sha=pushed_sha,
        ) from None
    if remote_sha != expected_sha:
        raise BranchIntegrationError(
            code,
            f"Remote {ref} SHA mismatch after push (expected {expected_sha[:12]})",
            local_merged=local_merged,
            pushed_commit_sha=pushed_sha,
        )


def push_working_branch(worktree_path: Path, working_branch: str) -> str:
    """Push ``working_branch`` to ``origin`` without force; verify and return HEAD SHA."""
    if not is_safe_branch_name(working_branch):
        raise BranchIntegrationError(ERR_PUSH_WORKING_BRANCH_FAILED, "Unsafe working branch name")
    head_sha = run_git(worktree_path, "rev-parse", "HEAD").strip()
    ref = f"refs/heads/{working_branch}"
    try:
        run_git(worktree_path, "push", "origin", f"{ref}:{ref}")
    except WorktreeError as exc:
        raise BranchIntegrationError(
            ERR_PUSH_WORKING_BRANCH_FAILED,
            redact_text(str(exc)),
        ) from None
    _verify_pushed_sha(worktree_path, ref, head_sha)
    return head_sha


def _fetch_and_check_origin(path: Path, target_branch: str) -> None:
    remotes = run_git(path, "remote").splitlines()
    if "origin" not in {r.strip() for r in remotes}:
        raise BranchIntegrationError(
            ERR_PUSH_TARGET_FAILED,
            "Remote 'origin' is not configured in repository",
        )
    try:
        run_git(path, "fetch", "origin", target_branch)
        ahead = run_git(
            path,
            "rev-list",
            "--count",
            f"refs/heads/{target_branch}..refs/remotes/origin/{target_branch}",
        ).strip()
    except WorktreeError as exc:
        raise BranchIntegrationError(
            ERR_REMOTE_DIVERGED,
            f"Failed to fetch origin/{target_branch}: {redact_text(str(exc))}",
        ) from None
    if int(ahead or "0") > 0:
        raise BranchIntegrationError(
            ERR_REMOTE_DIVERGED,
            f"Remote origin/{target_branch} has diverged ahead of local {target_branch}",
        )


def sync_working_branch_with_target(
    repo_path: Path,
    worktree_path: Path,
    working_branch: str,
    target_branch: str,
) -> bool:
    """Fetch origin and merge ``target_branch`` into ``working_branch`` if target moved."""
    del repo_path
    if not is_safe_branch_name(working_branch) or not is_safe_branch_name(target_branch):
        raise BranchIntegrationError(ERR_MERGE_CONFLICT, "Unsafe branch name for sync")
    _fetch_and_check_origin(worktree_path, target_branch)
    behind = run_git(
        worktree_path, "rev-list", "--count", f"HEAD..refs/heads/{target_branch}"
    ).strip()
    if int(behind or "0") == 0:
        return False
    try:
        run_git(worktree_path, "merge", "--no-ff", "--no-edit", f"refs/heads/{target_branch}")
    except WorktreeError as exc:
        _abort_merge(worktree_path)
        raise BranchIntegrationError(
            ERR_MERGE_CONFLICT,
            f"Conflict syncing {working_branch} with {target_branch}: {redact_text(str(exc))}",
        ) from None
    return True


def _ensure_clean_and_undiverged(
    repo_path: Path,
    target_branch: str,
    *,
    require_target_checked_out: bool = False,
) -> None:
    if run_git(repo_path, "status", "--porcelain").strip():
        raise BranchIntegrationError(
            ERR_DIRTY_WORKTREE,
            "Repository working tree has uncommitted changes; refusing to merge",
        )
    if require_target_checked_out:
        current = run_git(repo_path, "rev-parse", "--abbrev-ref", "HEAD").strip()
        if current != target_branch:
            raise BranchIntegrationError(
                ERR_TARGET_NOT_CHECKED_OUT,
                f"Repository HEAD is on '{current}', expected '{target_branch}'; "
                "refusing to switch branches",
            )
    _fetch_and_check_origin(repo_path, target_branch)


def _classify_target_push_error(message: str) -> str:
    lower = message.lower()
    if any(tok in lower for tok in ("protected", "hook declined", "permission", "403")):
        return ERR_PROTECTED_BRANCH
    if any(tok in lower for tok in ("non-fast-forward", "fetch first", "rejected")):
        return ERR_REMOTE_DIVERGED
    return ERR_PUSH_TARGET_FAILED


def merge_and_push_target(req: MergePushRequest) -> str:
    """Merge CI-verified commit into local ``target_branch`` and push to ``origin``."""
    if not is_safe_branch_name(req.working_branch) or not is_safe_branch_name(req.target_branch):
        raise BranchIntegrationError(ERR_MERGE_CONFLICT, "Unsafe branch name")
    with target_branch_lock(req.repo_path, req.target_branch):
        head_sha = run_git(req.worktree_path, "rev-parse", "HEAD").strip()
        if head_sha != req.verified_commit_sha:
            raise BranchIntegrationError(
                ERR_CI_FAILED,
                "Working branch HEAD changed after CI verification",
            )
        if req.expected_target_sha is not None:
            ref = f"refs/heads/{req.target_branch}"
            actual_target = run_git(req.repo_path, "rev-parse", ref).strip()
            if actual_target != req.expected_target_sha:
                raise BranchIntegrationError(
                    ERR_REMOTE_DIVERGED,
                    f"Local {req.target_branch} moved after CI verification",
                )
        _ensure_clean_and_undiverged(
            req.repo_path,
            req.target_branch,
            require_target_checked_out=req.require_target_checked_out,
        )
        return _checkout_merge_and_push(req)


def _checkout_merge_and_push(req: MergePushRequest) -> str:
    try:
        run_git(req.repo_path, "checkout", req.target_branch)
        run_git(req.repo_path, "merge", "--no-ff", "--no-edit", req.verified_commit_sha)
    except WorktreeError as exc:
        _abort_merge(req.repo_path)
        raise BranchIntegrationError(ERR_MERGE_CONFLICT, redact_text(str(exc))) from None
    merge_sha = run_git(req.repo_path, "rev-parse", "HEAD").strip()
    ref = f"refs/heads/{req.target_branch}"
    try:
        run_git(req.repo_path, "push", "origin", f"{ref}:{ref}")
    except WorktreeError as exc:
        msg = redact_text(str(exc))
        raise BranchIntegrationError(
            _classify_target_push_error(msg),
            f"Local {req.target_branch} merged ({merge_sha[:12]}) but push failed: {msg}",
            local_merged=True,
            pushed_commit_sha=merge_sha,
        ) from None
    _verify_pushed_sha(req.repo_path, ref, merge_sha, local_merged=True)
    return merge_sha


def _nonblank_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _extract_selected_branch(
    inputs: Mapping[str, Any] | None,
    context: Mapping[str, Any],
) -> tuple[str | None, str | None, Mapping[str, Any] | None]:
    target = _nonblank_str(context.get("targetBranch"))
    raw_impl = inputs.get("implement") if isinstance(inputs, Mapping) else None
    impl_map = raw_impl if isinstance(raw_impl, Mapping) else None
    impl_ref = _nonblank_str(impl_map.get("ref")) if impl_map is not None else None
    if target and impl_ref and target != impl_ref:
        raise ValueError("baseRef and targetBranch must match")
    return target, target or impl_ref, impl_map


def prepare_run_branches(
    profile: Mapping[str, Any],
    inputs: Mapping[str, Any] | None,
    context: dict[str, Any],
    *,
    has_implement: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Validate selected targetBranch/baseRef and propagate ref into implement inputs."""
    target, selected, raw_impl = _extract_selected_branch(inputs, context)
    if not selected:
        return (dict(inputs) if inputs is not None else None), context
    repo = profile.get("repository")
    raw_path = _nonblank_str(repo.get("path")) if isinstance(repo, Mapping) else None
    repo_path = Path(raw_path) if raw_path else None
    verify_local_branch_exists(repo_path, selected)
    next_inputs = dict(inputs or {})
    if has_implement or raw_impl is not None:
        next_impl = dict(raw_impl) if raw_impl is not None else {}
        next_impl.setdefault("ref", selected)
        next_inputs["implement"] = next_impl
    if target is not None:
        context["targetBranch"] = target
        _apply_target_refs(next_inputs, target)
    return next_inputs, context


def _apply_target_refs(next_inputs: dict[str, Any], target: str) -> None:
    for step_id in ("review", "test"):
        if isinstance(next_inputs.get(step_id), Mapping):
            next_inputs[step_id] = {**dict(next_inputs[step_id]), "ref": target}
