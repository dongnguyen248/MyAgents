"""Provenance helpers for resolving and stamping actual input snapshot SHAs and fingerprints."""

from __future__ import annotations

import hashlib
import stat
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from asf.agents._shared.code_agents import code_changeset
from asf.agents._shared.limits import MAX_FILE_SIZE_BYTES
from asf.tools._safe_open import read_contained_nofollow_bytes
from asf.tools.changeset import ChangeSet
from asf.tools.changeset_apply import resolve_within
from asf.tools.ports import RepositoryError
from asf.tools.worktree import WorktreeError, run_git

if TYPE_CHECKING:
    from asf.tools.local import LocalWorkspace

_CLEAN_DIGEST = "clean"
_MISSING_SENTINEL = b"<missing-or-nonfile>"
_IGNORED_CACHE_PARTS = frozenset({"__pycache__", ".pytest_cache"})
_MAX_SNAPSHOT_FILE_BYTES = MAX_FILE_SIZE_BYTES
_MAX_SNAPSHOT_TOTAL_BYTES = 2 * 1024 * 1024
_MIN_PORCELAIN_LEN = 4
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


def _is_runner_cache(path: str) -> bool:
    return any(part in _IGNORED_CACHE_PARTS for part in path.split("/"))


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        lstat = path.lstat()
    except OSError:
        return False
    return bool(_REPARSE_ATTR and (getattr(lstat, "st_file_attributes", 0) & _REPARSE_ATTR))


def _has_unsafe_link(root: Path, rel_path: str) -> bool:
    clean_rel = rel_path.rstrip("/")
    try:
        resolve_within(root, clean_rel)
    except RepositoryError:
        return True
    cur = root
    for part in PurePosixPath(clean_rel).parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            return True
    return False


def _git_head_sha(root: Path) -> str | None:
    if not (root / ".git").exists():
        return None
    try:
        sha = run_git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").strip()
    except WorktreeError:
        return None
    return sha or None


def _git_porcelain_entries(root: Path) -> list[tuple[str, str]] | None:
    try:
        raw = run_git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    except WorktreeError:
        return None
    tokens = raw.split("\0")
    entries: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        idx += 1
        if len(token) < _MIN_PORCELAIN_LEN:
            continue
        xy = token[:2]
        path = token[3:].replace("\\", "/")
        entries.append((xy, path))
        if (xy[0] in ("R", "C") or xy[1] in ("R", "C")) and idx < len(tokens):
            entries.append((xy, tokens[idx].replace("\\", "/")))
            idx += 1
    return entries


def _expected_pending_map(previous: ChangeSet | None) -> dict[str, tuple[str, bytes | None]]:
    if previous is None:
        return {}
    pending: dict[str, tuple[str, bytes | None]] = {}
    for change in previous.changes:
        if change.operation == "delete":
            pending[change.path] = ("delete", None)
        elif change.content is not None:
            pending[change.path] = (change.operation, change.content.encode("utf-8"))
    return pending


def _is_matching_pending_bytes(
    expected: tuple[str, bytes | None] | None,
    xy: str,
    data: bytes,
) -> bool:
    if expected is None or expected[0] == "delete" or xy[0] not in (" ", "?"):
        return False
    return data == expected[1]


def _inspect_entry(
    root: Path,
    entry: tuple[str, str],
    expected: tuple[str, bytes | None] | None,
    remaining: int,
) -> tuple[str, bytes] | None:
    xy, path = entry
    if _is_runner_cache(path):
        return ("skip", b"")
    clean_rel = path.rstrip("/")
    if _has_unsafe_link(root, clean_rel):
        return None
    target = root / Path(*PurePosixPath(clean_rel).parts)
    if not target.exists():
        is_valid_del = expected is not None and expected[0] == "delete" and xy == " D"
        return ("pending", b"") if is_valid_del else ("dirty", _MISSING_SENTINEL)
    data = read_contained_nofollow_bytes(root, clean_rel, min(_MAX_SNAPSHOT_FILE_BYTES, remaining))
    if data is None:
        return None
    kind = "pending" if _is_matching_pending_bytes(expected, xy, data) else "dirty"
    return (kind, data)


def _external_dirty_digest(
    root: Path,
    entries: list[tuple[str, str]],
    pending: dict[str, tuple[str, bytes | None]],
) -> str | None:
    dirty: list[tuple[str, str, bytes]] = []
    total_bytes = 0
    for xy, path in entries:
        inspected = _inspect_entry(
            root, (xy, path), pending.get(path), _MAX_SNAPSHOT_TOTAL_BYTES - total_bytes
        )
        if inspected is None:
            return None
        kind, content = inspected
        total_bytes += len(content)
        if total_bytes > _MAX_SNAPSHOT_TOTAL_BYTES:
            return None
        if kind == "dirty":
            dirty.append((path, xy, content))
    if not dirty:
        return _CLEAN_DIGEST
    digest = hashlib.sha256()
    for path, xy, content in sorted(dirty, key=lambda item: (item[0], item[1])):
        digest.update(path.encode("utf-8", errors="surrogateescape"))
        digest.update(b"\0")
        digest.update(xy.encode("ascii", errors="replace"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(content).digest())
        digest.update(b"\0")
    return digest.hexdigest()


def git_snapshot_provenance(
    root: Path,
    previous_changeset: ChangeSet | None = None,
) -> tuple[str, str] | None:
    """Return (head_sha, snapshot_fingerprint) for root, or None if unverifiable."""
    head_sha = _git_head_sha(root)
    if head_sha is None:
        return None
    entries = _git_porcelain_entries(root)
    if entries is None:
        return None
    pending = _expected_pending_map(previous_changeset)
    dirty_digest = _external_dirty_digest(root, entries, pending)
    if dirty_digest is None:
        return None
    snap = hashlib.sha256(f"{head_sha}\0{dirty_digest}".encode()).hexdigest()
    return head_sha, snap


def _previous_changeset_from_request(request: Any, role: str) -> ChangeSet | None:
    if role != "fix":
        return None
    for artifact in getattr(request, "artifacts", ()):
        if getattr(artifact, "type", None) == "CODE":
            try:
                return code_changeset(artifact)
            except Exception:
                return None
    return None


def resolve_workspace_provenance(
    workspace: LocalWorkspace,
    request: Any,
    role: str,
) -> tuple[str, str] | None:
    if role not in ("implement", "fix"):
        return None
    raw_ref = request.input.get("ref")
    ref = raw_ref if isinstance(raw_ref, str) and raw_ref.strip() else "HEAD"
    root = workspace.current_root(ref)
    if root is None:
        return None
    previous = _previous_changeset_from_request(request, role)
    return git_snapshot_provenance(root, previous)


def stamp_code_provenance_meta(
    result: Any,
    provenance: tuple[str, str] | None,
    role: str,
) -> None:
    if role not in ("implement", "fix") or not result.artifacts:
        return
    for artifact in result.artifacts:
        if artifact.type != "CODE":
            continue
        if provenance is not None:
            head_sha, snap_fp = provenance
            artifact.metadata["baseCommitSha"] = head_sha
            artifact.metadata["baseSnapshotFingerprint"] = snap_fp
        else:
            artifact.metadata.pop("baseCommitSha", None)
            artifact.metadata.pop("baseSnapshotFingerprint", None)
