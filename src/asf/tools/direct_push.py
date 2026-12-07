"""Fail-closed pre-flight and direct commit-and-push on targetBranch (no feature branch)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from asf.agents._shared.paths import check_denied_paths, validate_relative_path
from asf.agents._shared.security import redact_text, scan_secrets
from asf.common.constants.errors import (
    ERR_DIRTY_WORKTREE,
    ERR_NO_CHANGES,
    ERR_PUSH_TARGET_FAILED,
    ERR_SENSITIVE_DATA_DETECTED,
    ERR_TARGET_NOT_CHECKED_OUT,
)
from asf.tools.branch_integration import (
    BranchIntegrationError,
    _classify_target_push_error,
    _fetch_and_check_origin,
    _verify_pushed_sha,
    is_git_directory,
    is_safe_branch_name,
    target_branch_lock,
)
from asf.tools.worktree import WorktreeError, run_git


@dataclass(frozen=True)
class DirectPushRequest:
    """Inputs required to commit and push verified changes directly on targetBranch."""

    repo_path: Path
    target_branch: str
    changed_paths: tuple[str, ...]
    commit_message: str
    require_remote: bool = True


@dataclass(frozen=True)
class DirectPushResult:
    """Outcome of a direct commit-and-push on targetBranch."""

    target_branch: str
    commit_sha: str
    staged_paths: tuple[str, ...]
    pushed: bool


def _require_checked_out_branch(repo_path: Path, target_branch: str) -> None:
    if not is_safe_branch_name(target_branch):
        raise BranchIntegrationError(ERR_TARGET_NOT_CHECKED_OUT, "Unsafe target branch name")
    if not is_git_directory(repo_path):
        raise BranchIntegrationError(
            ERR_PUSH_TARGET_FAILED,
            "Project path is not a valid Git repository",
        )
    current = run_git(repo_path, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if current != target_branch:
        raise BranchIntegrationError(
            ERR_TARGET_NOT_CHECKED_OUT,
            f"Repository HEAD is on '{current}', expected '{target_branch}'; "
            "checkout targetBranch before running direct-push",
        )


def direct_push_preflight(
    repo_path: Path,
    target_branch: str,
    *,
    require_remote: bool = True,
) -> None:
    """Fail closed before edits if branch, working tree, or remote is not ready."""
    _require_checked_out_branch(repo_path, target_branch)
    if run_git(repo_path, "status", "--porcelain").strip():
        raise BranchIntegrationError(
            ERR_DIRTY_WORKTREE,
            "Repository working tree has uncommitted changes; clean or stash before direct-push",
        )
    if require_remote:
        _fetch_and_check_origin(repo_path, target_branch)


def _validate_and_scan_paths(repo_path: Path, paths: tuple[str, ...]) -> tuple[str, ...]:
    unique = tuple(dict.fromkeys(p.strip() for p in paths if p and p.strip()))
    if not unique:
        raise BranchIntegrationError(
            ERR_NO_CHANGES,
            "Direct-push refused because the task produced no file changes",
        )
    for rel in unique:
        issues = validate_relative_path(rel)
        if issues:
            raise BranchIntegrationError(ERR_PUSH_TARGET_FAILED, f"Invalid path '{rel}'")
        denied = check_denied_paths(rel)
        if denied:
            raise BranchIntegrationError(ERR_PUSH_TARGET_FAILED, f"Denied path '{rel}'")
        file_path = (repo_path / rel).resolve()
        if file_path.is_file():
            text = file_path.read_text(encoding="utf-8", errors="replace")
            if scan_secrets(text, rel):
                raise BranchIntegrationError(
                    ERR_SENSITIVE_DATA_DETECTED,
                    f"Secret detected in '{rel}'; refusing to commit or push",
                )
    return unique


def _stage_and_commit(req: DirectPushRequest, paths: tuple[str, ...]) -> str:
    try:
        run_git(req.repo_path, "add", "--", *paths)
        staged = run_git(req.repo_path, "diff", "--cached", "--name-only").strip()
        if not staged:
            raise BranchIntegrationError(
                ERR_NO_CHANGES,
                "No staged changes after applying ChangeSet; refusing empty commit",
            )
        message = redact_text(req.commit_message.strip()) or "chore: apply verified task changes"
        run_git(req.repo_path, "commit", "-m", message)
    except BranchIntegrationError:
        raise
    except WorktreeError as exc:
        raise BranchIntegrationError(ERR_PUSH_TARGET_FAILED, redact_text(str(exc))) from None
    return run_git(req.repo_path, "rev-parse", "HEAD").strip()


def _classify_push_failure(repo_path: Path, target_branch: str, message: str) -> str:
    code = _classify_target_push_error(message)
    if code != ERR_PUSH_TARGET_FAILED:
        return code
    try:
        _fetch_and_check_origin(repo_path, target_branch)
    except BranchIntegrationError as err:
        return err.code
    return code


def direct_commit_and_push(req: DirectPushRequest) -> DirectPushResult:
    """Stage exact paths, scan secrets, commit on targetBranch, and push without force."""
    _require_checked_out_branch(req.repo_path, req.target_branch)
    paths = _validate_and_scan_paths(req.repo_path, req.changed_paths)
    with target_branch_lock(req.repo_path, req.target_branch):
        commit_sha = _stage_and_commit(req, paths)
        ref = f"refs/heads/{req.target_branch}"
        try:
            run_git(req.repo_path, "push", "origin", f"{ref}:{ref}")
        except WorktreeError as exc:
            msg = redact_text(str(exc))
            code = _classify_push_failure(req.repo_path, req.target_branch, msg)
            raise BranchIntegrationError(
                code,
                f"Local commit {commit_sha[:12]} retained on {req.target_branch} "
                f"but push failed: {msg}",
                local_merged=True,
                pushed_commit_sha=commit_sha,
            ) from None
        _verify_pushed_sha(req.repo_path, ref, commit_sha, local_merged=True)
        return DirectPushResult(
            target_branch=req.target_branch,
            commit_sha=commit_sha,
            staged_paths=paths,
            pushed=True,
        )
