"""Opt-in .env loader for local GitLab smoke tests only."""

from __future__ import annotations

import os
from pathlib import Path

_SMOKE_PREFIX = "ASF_SMOKE_GITLAB_"
_MIN_SURROUNDING_QUOTES = 2


def find_repo_root(start: Path) -> Path:
    """Locate repository root by finding pyproject.toml above ``start``."""
    current = start.resolve()
    if current.is_file():
        current = current.parent
    while True:
        if (current / "pyproject.toml").is_file():
            return current
        if current.parent == current:
            return start.resolve().parent
        current = current.parent


def _parse_entry(line: str, prefix: str) -> tuple[str, str] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    raw_key, raw_val = stripped.split("=", 1)
    key = raw_key.strip()
    if not key.startswith(prefix):
        return None
    val = raw_val.strip()
    if len(val) >= _MIN_SURROUNDING_QUOTES and val[0] == val[-1] and val[0] in {"'", '"'}:
        val = val[1:-1]
    return key, val


def load_smoke_env(dotenv_path: Path, prefix: str = _SMOKE_PREFIX) -> list[str]:
    """Load ``ASF_SMOKE_GITLAB_*`` keys via setdefault; return invalid key reasons."""
    if not dotenv_path.is_file():
        return []
    problems: list[str] = []
    for line in dotenv_path.read_text(encoding="utf-8", errors="replace").splitlines():
        parsed = _parse_entry(line, prefix)
        if parsed is None:
            continue
        key, val = parsed
        if key in os.environ:
            continue
        if not val:
            problems.append(f"{key} (rỗng)")
        elif any(ch.isspace() for ch in val):
            problems.append(f"{key} (chứa khoảng trắng)")
        else:
            os.environ.setdefault(key, val)
    return problems


def validate_smoke_vars(
    required: tuple[str, ...],
    dotenv_path: Path | None = None,
) -> list[str]:
    """Load .env if present and return missing/invalid variable reasons."""
    path = dotenv_path if dotenv_path is not None else (find_repo_root(Path(__file__)) / ".env")
    problems = load_smoke_env(path)
    flagged = {item.split(" ", 1)[0] for item in problems}
    for name in required:
        if name in flagged:
            continue
        val = os.environ.get(name, "")
        if not val:
            problems.append(f"{name} (rỗng/thiếu)")
        elif any(ch.isspace() for ch in val):
            problems.append(f"{name} (chứa khoảng trắng)")
    return problems
